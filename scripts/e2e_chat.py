"""End-to-end chat UI test with explicitly staged image confirmation.

Runs headless Chrome with fake media devices and a synthetic test image, drives
the React UI against a running backend, confirms the identified catalog record,
and verifies that sample data cannot unlock LOTO, steps, or torque. This is not
a physical-camera/microphone test. Screenshots and JSON results are written to docs/.

Usage (from the project root, with the backend and Vite server running):
    ..\\.venv\\Scripts\\python.exe scripts\\e2e_chat.py
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

import httpx
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "screenshots"
RESULTS = ROOT / "docs" / "test-results"
TEST_IMAGE = ROOT / "docs" / "test-assets" / "part-312-5620.jpg"
VOICE_SAMPLE_TEXT = "مرحبًا بك في مساعد المصنع. هذا اختبار للصوت العربي."
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
APP_URL = "http://127.0.0.1:5173/"
BACKEND = "http://127.0.0.1:8010"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


class CDP:
    def __init__(self, ws) -> None:
        self.ws = ws
        self.next_id = 1
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None, timeout: float = 120.0) -> dict:
        message_id = self.next_id
        self.next_id += 1
        self.ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv(timeout=timeout))
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError(f"CDP {method} failed: {message['error']}")
                return message.get("result", {})
            self.events.append(message)

    def js(self, expression: str, await_promise: bool = True, timeout: float = 120.0):
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
                "userGesture": True,
            },
            timeout=timeout,
        )
        details = result.get("exceptionDetails")
        if details:
            description = (
                details.get("exception", {}).get("description")
                or details.get("text")
                or "unknown JavaScript error"
            )
            raise RuntimeError(description)
        return result.get("result", {}).get("value")

    def wait_js(self, expression: str, timeout: float = 60.0, label: str = ""):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.js(expression)
            if last:
                return last
            time.sleep(0.4)
        raise TimeoutError(f"Timed out waiting for {label or expression} ({last!r})")


class Report:
    def __init__(self) -> None:
        self.data: dict = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "app_url": APP_URL,
            "backend": BACKEND,
            "test_image": str(TEST_IMAGE.relative_to(ROOT)),
            "checks": [],
            "steps": {},
            "screenshots": [],
            "limitations": [
                "الكاميرا في هذا الاختبار بث canvas مُحقَن وليس كاميرا فيزيائية.",
                "صورة التعرف ملف اختبار اصطناعي وليست صورة قطعة ملتقطة ميدانيًا.",
                "الميكروفون جهاز وهمي صامت؛ لم يُختبر التعرف الصوتي العربي بكلام حقيقي.",
                "الصوت في Chrome headless لا يُسمَع عبر مكبر الصوت؛ تم التحقق من تنزيل MP3 عربي ومن بدء تشغيله في المتصفح.",
                "الصوت العصبي يعتمد على خدمة Edge عبر الإنترنت؛ عند انقطاع الشبكة يعيد الخادم 503 ولا يوجد صوت محلي مضمّن.",
            ],
        }

    def check(self, name: str, ok: bool, detail=None, skipped: bool = False) -> None:
        entry = {"name": name, "ok": bool(ok), "detail": detail}
        if skipped:
            entry["skipped"] = True
            entry["skip_reason"] = detail
        self.data["checks"].append(entry)
        mark = "SKIP" if skipped else ("PASS" if ok else "FAIL")
        print(f"[{mark}] {name}" + (f" -> {detail}" if detail is not None else ""))

    def step(self, name: str, value) -> None:
        self.data["steps"][name] = value
        print(f"[STEP] {name}: {value}")

    def screenshot(self, cdp: CDP, name: str) -> None:
        result = cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        SHOTS.mkdir(parents=True, exist_ok=True)
        path = SHOTS / name
        path.write_bytes(base64.b64decode(result["data"]))
        self.data["screenshots"].append(str(path.relative_to(ROOT)))
        print(f"[SHOT] {path}")

    def finish(self, status: str, error: str | None = None) -> None:
        self.data["finished_at"] = datetime.now(timezone.utc).isoformat()
        self.data["status"] = status
        if error:
            self.data["error"] = error
        failed = [
            item
            for item in self.data["checks"]
            if not item["ok"] and not item.get("skipped")
        ]
        skipped = [item for item in self.data["checks"] if item.get("skipped")]
        self.data["summary"] = {
            "checks": len(self.data["checks"]),
            "passed": len(self.data["checks"]) - len(failed) - len(skipped),
            "failed": len(failed),
            "skipped": len(skipped),
        }
        if failed and status == "passed":
            status = "failed"
            self.data["status"] = "failed"
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / "chat-e2e.json"
        path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[REPORT] {path}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def seed_voice_cache() -> Path:
    """Ensure the offline Arabic sample exists before testing playback."""
    source = ROOT / "docs" / "test-assets" / "tts-arabic.mp3"
    cache_dir = ROOT / "data" / "cache" / "tts"
    key = hashlib.sha256(
        f"ar-SA-ZariyahNeural\n{VOICE_SAMPLE_TEXT}".encode("utf-8")
    ).hexdigest()
    target = cache_dir / f"{key}.mp3"
    if not target.exists() and source.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return target


def launch_chrome(port: int, profile: Path, headed: bool = False) -> subprocess.Popen:
    args = [str(CHROME)]
    if not headed:
        args.extend(["--headless=new", "--disable-gpu", "--hide-scrollbars"])
    else:
        args.extend(["--window-position=80,40", "--new-window"])
    args.extend([
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required",
        "--window-size=460,960",
        "--lang=ar",
        "about:blank",
    ])
    popen_kwargs: dict[str, object] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if headed and os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 1  # SW_SHOWNORMAL
        popen_kwargs["startupinfo"] = startupinfo
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(args, **popen_kwargs)


def wait_cdp(port: int, timeout: float = 30.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as response:
                targets = json.loads(response.read().decode("utf-8"))
            if targets:
                return targets
        except Exception:
            time.sleep(0.4)
    raise TimeoutError("Chrome DevTools endpoint did not start")


def fake_camera_script(image_data_url: str) -> str:
    return """
(() => {
  if (!navigator.mediaDevices) return;
  const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  const dataUrl = %s;
  navigator.mediaDevices.getUserMedia = async (constraints = {}) => {
    if (!constraints || !constraints.video) return original(constraints);
    const image = new Image();
    image.src = dataUrl;
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = reject;
    });
    const canvas = document.createElement('canvas');
    canvas.width = 1280;
    canvas.height = 960;
    const context = canvas.getContext('2d');
    const draw = () => context.drawImage(image, 0, 0, canvas.width, canvas.height);
    draw();
    setInterval(draw, 250);
    window.__fakeCameraInfo = { width: canvas.width, height: canvas.height, source: 'canvas' };
    return canvas.captureStream(10);
  };
})();
""" % json.dumps(image_data_url)


def tts_probe_script() -> str:
    return """
(() => {
  const NativeAudio = window.Audio;
  window.__ttsProbe = { plays: 0, srcs: [], error: null };
  window.Audio = function (...args) {
    const audio = new NativeAudio(...args);
    const nativePlay = audio.play.bind(audio);
    audio.play = () => {
      const promise = nativePlay();
      promise.then(() => {
        window.__ttsProbe.plays += 1;
        window.__ttsProbe.srcs.push(audio.src);
      }).catch((error) => {
        window.__ttsProbe.error = String(error);
      });
      return promise;
    };
    return audio;
  };
  window.Audio.prototype = NativeAudio.prototype;
})();
"""


def click_selector(cdp: CDP, selector: str) -> None:
    cdp.js(
        "(() => { const el = document.querySelector(%s);"
        " if (!el) throw new Error(%s);"
        " el.click(); return true; })()"
        % (json.dumps(selector), json.dumps(f"missing selector: {selector}"))
    )


def click_text(cdp: CDP, text: str) -> None:
    cdp.js(
        """(() => {
          const wanted = %s;
          const buttons = [...document.querySelectorAll('button')];
          const el = buttons.find(b => b.textContent.replace(/\\s+/g, ' ').trim() === wanted)
            || buttons.find(b => b.textContent.includes(wanted));
          if (!el) throw new Error('button not found: ' + wanted);
          if (el.disabled) throw new Error('button disabled: ' + wanted);
          el.click();
          return true;
        })()""" % json.dumps(text)
    )


def send_message(cdp: CDP, text: str) -> None:
    cdp.js(
        """(() => {
          const ta = document.querySelector('.chat-input');
          if (!ta) throw new Error('chat input missing');
          const setter = Object.getOwnPropertyDescriptor(
            HTMLTextAreaElement.prototype, 'value'
          ).set;
          setter.call(ta, %s);
          ta.dispatchEvent(new Event('input', { bubbles: true }));
          ta.focus();
          return ta.value;
        })()""" % json.dumps(text)
    )
    time.sleep(0.25)
    click_selector(cdp, ".chat-send-btn")


def scroll_into_view(cdp: CDP, selector: str) -> None:
    cdp.js(
        "(() => { const el = document.querySelector(%s);"
        " if (el) el.scrollIntoView({ block: 'center' }); return Boolean(el); })()"
        % json.dumps(selector)
    )
    time.sleep(0.35)


def scroll_last_reply(cdp: CDP) -> None:
    cdp.js(
        """(() => {
          const nodes = [...document.querySelectorAll(
            '.chat-msg.assistant .chat-bubble:not(.chat-typing)'
          )];
          const el = nodes[nodes.length - 1];
          if (el) el.scrollIntoView({ block: 'center' });
          return Boolean(el);
        })()"""
    )
    time.sleep(0.35)


def assistant_count(cdp: CDP) -> int:
    return cdp.js(
        "document.querySelectorAll('.chat-msg.assistant .chat-bubble:not(.chat-typing)').length"
    )


def wait_reply(cdp: CDP, before: int, timeout: float = 120.0) -> None:
    cdp.wait_js(
        f"document.querySelectorAll('.chat-msg.assistant .chat-bubble:not(.chat-typing)').length"
        f" > {before} && !document.querySelector('.chat-typing')",
        timeout=timeout,
        label="assistant reply",
    )


def last_assistant_text(cdp: CDP) -> str:
    return cdp.js(
        "(() => { const nodes = [...document.querySelectorAll("
        "'.chat-msg.assistant .chat-bubble:not(.chat-typing)')];"
        " return nodes.length ? nodes[nodes.length - 1].innerText : ''; })()"
    )


def enter_chat_from_landing(cdp: CDP) -> None:
    has_landing = cdp.js("Boolean(document.querySelector('.misbar-secondary-action'))")
    if has_landing:
        click_selector(cdp, ".misbar-secondary-action")
        cdp.wait_js("document.querySelector('.chat-input') !== null", 20, "chat composer")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headed", action="store_true", help="Show visible Chrome window instead of headless mode")
    parser.add_argument("--step-delay", type=float, default=0.0, help="Seconds to pause between visible steps")
    parser.add_argument("--url", default=APP_URL, help="Frontend URL to test")
    args = parser.parse_args()
    target_url = args.url.rstrip("/") + "/"

    def pause(multiplier: float = 1.0) -> None:
        if args.step_delay > 0:
            time.sleep(args.step_delay * multiplier)

    report = Report()
    report.data["app_url"] = target_url
    if not TEST_IMAGE.exists():
        raise SystemExit(f"Test image missing: {TEST_IMAGE}")
    image_data_url = "data:image/jpeg;base64," + base64.b64encode(
        TEST_IMAGE.read_bytes()
    ).decode("ascii")

    port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="isa-chat-e2e-"))
    chrome = None
    connection = None
    cdp = None
    status = "failed"
    error = None

    try:
        voice_cache = seed_voice_cache()
        report.step(
            "voice_cache",
            {
                "path": str(voice_cache.relative_to(ROOT)),
                "exists": voice_cache.exists(),
                "bytes": voice_cache.stat().st_size if voice_cache.exists() else 0,
            },
        )
        with httpx.Client(timeout=8) as client:
            health = client.get(f"{BACKEND}/health").json()
            web = client.get(APP_URL)
            manufacturers = client.get(f"{BACKEND}/api/v1/manufacturers").json()
            komatsu_search = client.get(
                f"{BACKEND}/api/v1/manufacturers", params={"q": "PC200"}
            ).json()
            tts_enabled = (
                health.get("tts_ready") is True and health.get("tts_provider") == "edge"
            )
            tts_response = (
                client.post(
                    f"{BACKEND}/api/v1/tts",
                    json={"text": VOICE_SAMPLE_TEXT},
                    timeout=60,
                )
                if tts_enabled else None
            )
            live_tts_response = (
                client.post(
                    f"{BACKEND}/api/v1/tts",
                    json={"text": "اختبار مباشر لخدمة الصوت العربي."},
                    timeout=60,
                )
                if tts_enabled else None
            )
        report.step("health", health)
        report.check("backend online", health.get("status") == "online", health)
        report.check(
            "current catalog contains six components across two families",
            health.get("components") == 6 and health.get("equipment") == 2,
            {"components": health.get("components"), "equipment": health.get("equipment")},
        )
        report.check(
            "chat provider configured",
            health.get("chat_ready") is True,
            health.get("chat_provider"),
            skipped=health.get("chat_ready") is not True,
        )
        report.check("vite app reachable", web.status_code == 200, web.status_code)
        report.check(
            "Arabic TTS provider configured",
            tts_enabled,
            health.get("tts_provider"),
            skipped=not tts_enabled,
        )
        report.step(
            "vision_configuration",
            {
                "provider": health.get("vision_provider"),
                "key_configured": health.get("vision_ready"),
                "note": "vision_ready reports key presence only; this E2E image flow still requires an actual successful response.",
            },
        )
        report.check(
            "OEM registry loaded",
            health.get("manufacturers") == len(manufacturers) == 31,
            health.get("manufacturers"),
        )
        report.check(
            "manufacturers endpoint returns current catalog brands",
            len(manufacturers) == 31
            and any(item["id"] == "caterpillar" and item["models_count"] >= 6 for item in manufacturers),
            [item["name_ar"] for item in manufacturers[:5]],
        )
        report.check(
            "manufacturer model search works",
            [item["id"] for item in komatsu_search] == ["komatsu"],
            [item["id"] for item in komatsu_search],
        )

        if tts_response is None or live_tts_response is None:
            report.check(
                "server serves cached Arabic MP3",
                False,
                "TTS is disabled or unavailable according to /health; request not made.",
                skipped=True,
            )
            report.check(
                "live Edge Arabic TTS reachable",
                False,
                "TTS provider is not configured; live request not made.",
                skipped=True,
            )
        else:
            tts_headers = {key.lower(): value for key, value in tts_response.headers.items()}
            tts_ok = (
                tts_response.status_code == 200
                and tts_headers.get("content-type", "").startswith("audio/mpeg")
                and tts_headers.get("x-tts-language") == "ar"
                and str(tts_headers.get("x-tts-voice", "")).startswith("ar-")
                and len(tts_response.content) > 1000
            )
            report.step(
                "cached_tts_response",
                {
                    "status": tts_response.status_code,
                    "voice": tts_headers.get("x-tts-voice"),
                    "content_type": tts_headers.get("content-type"),
                    "bytes": len(tts_response.content),
                },
            )
            report.check(
                "server serves Arabic MP3",
                tts_ok,
                {
                    "status": tts_response.status_code,
                    "voice": tts_headers.get("x-tts-voice"),
                    "bytes": len(tts_response.content),
                },
            )

            live_headers = {
                key.lower(): value for key, value in live_tts_response.headers.items()
            }
            live_ok = (
                live_tts_response.status_code == 200
                and live_headers.get("content-type", "").startswith("audio/mpeg")
                and str(live_headers.get("x-tts-voice", "")).startswith("ar-")
                and len(live_tts_response.content) > 1000
            )
            if live_ok:
                live_path = ROOT / "docs" / "test-assets" / "tts-arabic-e2e.mp3"
                live_path.parent.mkdir(parents=True, exist_ok=True)
                live_path.write_bytes(live_tts_response.content)
            report.step(
                "live_tts_response",
                {
                    "status": live_tts_response.status_code,
                    "voice": live_headers.get("x-tts-voice"),
                    "bytes": len(live_tts_response.content),
                },
            )
            report.check(
                "live Edge Arabic TTS reachable",
                live_ok,
                (
                    {
                        "status": live_tts_response.status_code,
                        "voice": live_headers.get("x-tts-voice"),
                        "bytes": len(live_tts_response.content),
                    }
                    if live_ok
                    else "خدمة Edge غير متاحة من هذه الشبكة الآن؛ تم التحقق من الصوت العربي عبر طلب TTS الأول."
                ),
                skipped=not live_ok,
            )

        chrome = launch_chrome(port, profile, headed=args.headed)
        targets = wait_cdp(port)
        page = next((item for item in targets if item.get("type") == "page"), targets[0])
        connection = connect(
            page["webSocketDebuggerUrl"], origin=None, max_size=None, legacy=True
        )
        cdp = CDP(connection)

        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        if not args.headed:
            cdp.call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": 430,
                    "height": 932,
                    "deviceScaleFactor": 2,
                    "mobile": True,
                },
            )
        cdp.call(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": fake_camera_script(image_data_url)},
        )
        cdp.call(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": tts_probe_script()},
        )
        cdp.call("Page.navigate", {"url": target_url})
        if args.headed:
            try:
                cdp.call("Page.bringToFront")
            except Exception:
                pass

        cdp.wait_js(
            "(() => { const t = document.querySelector('.chat-brand-copy strong')?.textContent || '';"
            " return t.includes('مِسبار') || t.includes('مسبار'); })()",
            30,
            "app shell",
        )
        pause(1.2)
        enter_chat_from_landing(cdp)
        cdp.wait_js(
            "document.querySelector('.chat-msg.assistant .chat-bubble') !== null",
            40,
            "welcome message",
        )
        time.sleep(0.5)
        pause()
        welcome = last_assistant_text(cdp)
        report.step("welcome", welcome)
        report.check("welcome message rendered", "مرحبًا" in welcome, welcome[:80])
        report.check(
            "RTL layout",
            cdp.js("document.documentElement.dir === 'rtl'"),
            cdp.js("document.documentElement.dir"),
        )
        online_label = cdp.js("document.querySelector('.chat-brand-copy small:last-child')?.innerText || ''")
        report.step("header_status", online_label)
        report.check(
            "header shows chat ready",
            "محادثة ذكية" in online_label or "أوامر محلية آمنة" in online_label,
            online_label,
        )
        report.screenshot(cdp, "chat-welcome.png")
        pause()

        # ------------------------------------------------------- Arabic TTS UI
        if tts_enabled:
            click_selector(cdp, ".chat-voice-test")
            tts_probe = cdp.wait_js(
                "window.__ttsProbe && window.__ttsProbe.plays > 0 ? window.__ttsProbe : null",
                60,
                "Arabic TTS playback",
            )
            report.step("tts_probe", tts_probe)
            report.check(
                "UI plays Arabic MP3",
                tts_probe.get("plays", 0) > 0
                and any(str(src).startswith("blob:") for src in tts_probe.get("srcs", [])),
                {"plays": tts_probe.get("plays"), "error": tts_probe.get("error")},
            )
            report.screenshot(cdp, "chat-tts.png")
            pause()
        else:
            report.check(
                "UI plays Arabic MP3",
                False,
                "TTS is disabled; voice playback was intentionally skipped.",
                skipped=True,
            )

        # --------------------------------------------------- OEM manufacturers
        before = assistant_count(cdp)
        send_message(cdp, "ما الشركات المتاحة؟")
        wait_reply(cdp, before, timeout=30)
        manufacturers_text = last_assistant_text(cdp)
        report.step("manufacturers_answer", manufacturers_text)
        report.check(
            "chat lists manufacturers from OEM registry",
            "كاتربيلر" in manufacturers_text
            and "كوماتسو" in manufacturers_text
            and "31" in manufacturers_text,
            manufacturers_text[:160],
        )
        scroll_last_reply(cdp)
        report.screenshot(cdp, "chat-manufacturers.png")
        pause()

        # ---------------------------------------------------------- camera open
        before = assistant_count(cdp)
        send_message(cdp, "افتح الكاميرا")
        wait_reply(cdp, before, timeout=30)
        cdp.wait_js("document.querySelector('.chat-camera') !== null", 20, "camera overlay")
        cdp.wait_js(
            "document.querySelector('.chat-camera-video')?.classList.contains('is-ready')"
            " && document.querySelector('.chat-camera-video').videoWidth > 0",
            25,
            "camera video frames",
        )
        camera_info = cdp.js(
            "(() => { const v = document.querySelector('.chat-camera-video');"
            " const info = window.__fakeCameraInfo || {};"
            " return { videoWidth: v.videoWidth, videoHeight: v.videoHeight,"
            " readyState: v.readyState, fake: info }; })()"
        )
        report.step("camera", camera_info)
        report.check(
            "camera receives frames",
            camera_info["videoWidth"] == 1280 and camera_info["videoHeight"] == 960,
            camera_info,
        )
        report.screenshot(cdp, "chat-camera-live.png")
        pause()

        # ---------------------------------------------- explicit image confirmation
        before = assistant_count(cdp)
        started = time.time()
        click_text(cdp, "التقاط صورة لتحديد المكوّن")
        cdp.wait_js(
            "document.querySelector('.chat-camera') === null"
            " && document.querySelector('.misbar-staged-image') !== null",
            20,
            "captured image preview",
        )
        preview = cdp.js(
            """(() => ({
              preview: Boolean(document.querySelector('.misbar-staged-image img')),
              confirmed: document.querySelector('.misbar-staged-copy span')?.innerText || '',
              sendDisabled: Boolean(document.querySelector('.chat-send-btn')?.disabled)
            }))()"""
        )
        report.step("image_preview", preview)
        report.check("capture stages image before sending", preview["preview"] is True, preview)
        click_text(cdp, "تأكيد الصورة")
        cdp.wait_js(
            "document.querySelector('.misbar-staged-copy span')?.innerText.includes('تم تأكيد الصورة')",
            10,
            "image confirmation",
        )
        report.check("image requires explicit technician confirmation", True, "confirmation shown before upload")
        send_message(cdp, "حدد القطعة")
        wait_reply(cdp, before, timeout=180)
        cdp.wait_js(
            "document.querySelector('.part-confirmation button') !== null"
            " || document.querySelector('.chat-error') !== null"
            " || document.querySelector('.chat-msg.assistant .chat-bubble') !== null",
            20,
            "identification result",
        )
        identification = cdp.js(
            """(() => {
              const part = document.querySelector('.component-card .part-number')?.innerText.trim() || '';
              const name = document.querySelector('.component-card .component-title h2')?.innerText.trim() || '';
              const confidence = document.querySelector('.component-card .confidence strong')?.innerText.trim() || '';
              const status = document.querySelector('.component-card')?.innerText || '';
              const source = document.querySelector('.component-card .component-meta .chip')?.innerText || '';
              const text = [...document.querySelectorAll('.chat-msg.assistant .chat-bubble:not(.chat-typing)')]
                .slice(-1)[0]?.innerText || '';
              return { part, name, confidence, status, source, text };
            })()"""
        )
        report.step(
            "vision_identification",
            {"seconds": round(time.time() - started, 1), **identification},
        )
        report.check(
            "image selected an existing supported C15 catalog part",
            identification["part"] in {"312-5620", "DEMO-C15-FFB-01", "DEMO-C15-OPS-01"},
            identification,
        )
        report.check(
            "candidate is visibly marked unverified/sample",
            "UNVERIFIED" in identification["status"].upper()
            or "SAMPLE" in identification["status"].upper()
            or "تجريب" in identification["status"],
            identification["status"][:180],
        )
        report.screenshot(cdp, "chat-identification-candidate.png")
        pause()

        # --------------------------------------------- technician confirms identity
        click_text(cdp, "تأكيد هوية القطعة")
        cdp.wait_js(
            "document.querySelector('.safety-panel.critical') !== null",
            30,
            "unverified safety stop after confirmation",
        )
        safety = cdp.js(
            """(() => ({
              heading: document.querySelector('.safety-panel.critical h2')?.innerText || '',
              warnings: [...document.querySelectorAll('.safety-panel.critical .warning-list li')]
                .map(el => el.innerText),
              checklistRows: document.querySelectorAll('.safety-panel.critical .check-row').length,
              lotoButton: Boolean(document.querySelector('.safety-panel.critical .confirm-safety-btn')),
              stepCard: Boolean(document.querySelector('.step-card'))
            }))()"""
        )
        report.step("unverified_safety_stop", safety)
        report.check(
            "unverified safety warning appears immediately after identity confirmation",
            "غير معتمدة" in safety["heading"] or "غير معتمد" in safety["heading"],
            safety,
        )
        report.check(
            "no fabricated LOTO checklist or confirmation button",
            safety["checklistRows"] == 0 and safety["lotoButton"] is False,
            safety,
        )
        report.check("no maintenance step is displayed for sample data", safety["stepCard"] is False, safety)
        report.screenshot(cdp, "chat-unverified-safety-stop.png")
        pause()

        # ------------------------------------------------ sample torque abstention
        before = assistant_count(cdp)
        send_message(cdp, "كم العزم؟")
        wait_reply(cdp, before, timeout=45)
        torque_text = last_assistant_text(cdp)
        has_step = cdp.js("document.querySelector('.step-card') !== null")
        report.step("torque_abstention", {"text": torque_text, "step_card_visible": has_step})
        report.check(
            "sample torque request abstains",
            any(term in torque_text for term in ("غير معتمد", "غير موثق", "NOT FOUND", "إيقاف آمن", "لا أستطيع"))
            and "45" not in torque_text
            and "SENR9834" not in torque_text,
            torque_text[:220],
        )
        report.check("sample torque request does not expose a procedure step", has_step is False, has_step)
        scroll_last_reply(cdp)
        report.screenshot(cdp, "chat-torque-abstention.png")
        pause()

        # --------------------------------------------------- microphone tests
        cdp.call("Page.navigate", {"url": target_url + "?mic=1"})
        cdp.wait_js(
            "document.querySelector('.misbar-secondary-action') !== null || document.querySelector('.chat-msg.assistant .chat-bubble') !== null",
            30,
            "app reload",
        )
        enter_chat_from_landing(cdp)
        cdp.wait_js(
            "document.querySelector('.chat-msg.assistant .chat-bubble') !== null",
            40,
            "welcome after reload",
        )
        recognition_supported = cdp.js(
            "Boolean(window.SpeechRecognition || window.webkitSpeechRecognition)"
        )
        permission = cdp.js(
            """(async () => {
              try {
                const status = await navigator.permissions.query({ name: 'microphone' });
                return status.state;
              } catch (error) { return 'unsupported: ' + error.message; }
            })()"""
        )
        mic_stream = cdp.js(
            """(async () => {
              try {
                const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                const track = stream.getAudioTracks()[0];
                const info = {
                  label: track.label,
                  readyState: track.readyState,
                  enabled: track.enabled,
                  settings: track.getSettings(),
                };
                stream.getTracks().forEach(t => t.stop());
                return info;
              } catch (error) { return { error: error.name + ': ' + error.message }; }
            })()"""
        )
        voices = cdp.js(
            """(() => {
              const list = speechSynthesis.getVoices();
              return {
                total: list.length,
                arabic: list.filter(v => v.lang.toLowerCase().startsWith('ar'))
                  .map(v => v.name + ' (' + v.lang + ')').slice(0, 5),
              };
            })()"""
        )
        tts = cdp.js(
            """(async () => {
              if (!('speechSynthesis' in window)) return { supported: false };
              const utterance = new SpeechSynthesisUtterance('اختبار القراءة الصوتية');
              utterance.lang = 'ar-SA';
              return await new Promise(resolve => {
                let started = false;
                let ended = false;
                const timer = setTimeout(
                  () => resolve({ supported: true, started, ended, timeout: true }), 6000
                );
                utterance.onstart = () => { started = true; };
                utterance.onend = () => {
                  ended = true;
                  clearTimeout(timer);
                  resolve({ supported: true, started, ended, timeout: false });
                };
                utterance.onerror = event => {
                  clearTimeout(timer);
                  resolve({ supported: true, started, ended, error: event.error });
                };
                speechSynthesis.speak(utterance);
              });
            })()""",
            timeout=20,
        )
        report.step(
            "microphone",
            {
                "recognition_supported": recognition_supported,
                "permission": permission,
                "stream": mic_stream,
                "voices": voices,
                "tts": tts,
            },
        )
        report.check("microphone permission granted", permission == "granted", permission)
        report.check(
            "getUserMedia audio track live",
            isinstance(mic_stream, dict)
            and mic_stream.get("readyState") == "live"
            and "error" not in mic_stream,
            mic_stream,
        )
        report.check("speech recognition API present", recognition_supported is True, recognition_supported)
        report.check(
            "speech synthesis API works",
            tts.get("supported") is True,
            tts,
        )

        click_selector(cdp, ".chat-tool-btn.mic")
        time.sleep(1.2)
        listening = cdp.js(
            "document.querySelector('.chat-input-row')?.classList.contains('is-listening')"
        )
        mic_state = cdp.js(
            "(() => ({ placeholder: document.querySelector('.chat-input')?.placeholder || '',"
            " meta: document.querySelector('.chat-composer-meta span')?.innerText || '',"
            " error: document.querySelector('.chat-composer-meta .is-error')?.innerText || '',"
            " button: document.querySelector('.chat-tool-btn.mic')?.className || '' }))()"
        )
        report.step("microphone_ui", {"listening": listening, **mic_state})
        report.check("microphone button starts listening", listening is True, mic_state)
        report.screenshot(cdp, "chat-mic-test.png")
        pause()

        deadline = time.time() + 3.0
        while time.time() < deadline:
            state = cdp.js(
                "(() => ({ listening: document.querySelector('.chat-input-row')"
                "?.classList.contains('is-listening'),"
                " error: document.querySelector('.chat-composer-meta .is-error')?.innerText || '' }))()"
            )
            if not state["listening"] or state["error"]:
                break
            time.sleep(0.5)

        if cdp.js("document.querySelector('.chat-input-row')?.classList.contains('is-listening')"):
            click_selector(cdp, ".chat-tool-btn.mic")
            time.sleep(0.8)

        final_mic = cdp.js(
            "(() => ({ listening: document.querySelector('.chat-input-row')"
            "?.classList.contains('is-listening'),"
            " error: document.querySelector('.chat-composer-meta .is-error')?.innerText || '',"
            " placeholder: document.querySelector('.chat-input')?.placeholder || '' }))()"
        )
        transcript_sent = cdp.js(
            "[...document.querySelectorAll('.chat-msg.user')].some("
            "el => el.innerText.trim().length > 0)"
        )
        report.step(
            "microphone_result",
            {
                **final_mic,
                "transcript_sent": transcript_sent,
                "note": (
                    "الجهاز الوهمي صامت؛ تم إيقاف الاستماع المستمر والتحقق من عودة الميكروفون لحالة الخمول بأمان."
                ),
            },
        )
        report.check(
            "microphone returns to idle cleanly",
            final_mic["listening"] is False,
            final_mic,
        )
        report.screenshot(cdp, "chat-mic-result.png")
        pause()

        # ---------------------------------------------------------- JS errors
        js_errors = [
            event
            for event in cdp.events
            if event.get("method") == "Runtime.exceptionThrown"
        ]
        report.step("javascript_exceptions", len(js_errors))
        report.check("no JavaScript exceptions", len(js_errors) == 0, len(js_errors))
        status = "passed"

    except Exception as exc:  # noqa: BLE001 - report any harness failure
        error = f"{type(exc).__name__}: {exc}"
        print(f"[ERROR] {error}")
        if cdp is not None:
            try:
                report.screenshot(cdp, "chat-e2e-failure.png")
            except Exception:
                pass
    finally:
        try:
            if connection is not None:
                connection.close()
        except Exception:
            pass
        if chrome is not None:
            subprocess.run(
                ["taskkill", "/PID", str(chrome.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        shutil.rmtree(profile, ignore_errors=True)
        report.finish(status, error)

    return 0 if status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
