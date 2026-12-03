"""Measure MISBAR API latency without exposing provider credentials.

Measures:
- Identify: image-based request through the configured vision provider.
- Ask: general chat request through the configured chat provider.
- Manual search: BM25 lexical retrieval (local indexed text, not an AI provider call).

Provider-backed requests are skipped unless /health reports the corresponding
provider key as configured. /health readiness means configuration presence only;
it does not prove that the provider is reachable. Manual search is skipped when
it is disabled or when authentication is required and this script has no session.
"""

from __future__ import annotations

import argparse
import base64
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = ROOT / "docs" / "test-assets" / "part-312-5620.jpg"


@dataclass
class Measurement:
    operation: str
    status: str
    samples_ms: list[float]
    detail: str

    @property
    def average_ms(self) -> float | None:
        return statistics.mean(self.samples_ms) if self.samples_ms else None

    @property
    def median_ms(self) -> float | None:
        return statistics.median(self.samples_ms) if self.samples_ms else None


def measure(
    client: httpx.Client,
    operation: str,
    method: str,
    path: str,
    *,
    runs: int,
    json_body: dict | None = None,
    params: dict | None = None,
    timeout: float = 120.0,
) -> Measurement:
    samples: list[float] = []
    detail = ""
    for index in range(runs):
        started = time.perf_counter()
        try:
            response = client.request(
                method,
                path,
                json=json_body,
                params=params,
                timeout=timeout,
            )
            elapsed = (time.perf_counter() - started) * 1000
            samples.append(elapsed)
            detail = f"HTTP {response.status_code}"
            try:
                payload = response.json()
            except ValueError:
                payload = None
            body = payload.get("detail", payload) if isinstance(payload, dict) else {}
            code = body.get("code") if isinstance(body, dict) else None
            if code:
                detail += f" ({code})"
            if response.status_code == 404 and code == "manual_search_disabled":
                return Measurement(operation, "SKIPPED", samples, "Manual search is disabled in this runtime.")
            if isinstance(payload, dict) and payload.get("status") == "error":
                error = payload.get("error") or {}
                detail += f"; application_error={error.get('code', 'unknown')}"
            if response.is_error and response.status_code in {401, 403, 404}:
                break
            if index == 0 and response.is_success and isinstance(payload, dict):
                if "hits" in payload:
                    detail += f"; hits={len(payload.get('hits', []))}"
                method_name = payload.get("retrieval_method")
                if method_name:
                    detail += f"; method={method_name}"
        except httpx.HTTPError as exc:
            detail = f"{type(exc).__name__}: {exc}"
            break

    if not samples:
        return Measurement(operation, "FAILED", [], detail or "No response")
    if "application_error=" in detail:
        status = "APP_ERROR"
    elif detail.startswith("HTTP 2"):
        status = "OK"
    else:
        status = "HTTP_ERROR"
    return Measurement(operation, status, samples, detail)


def skipped(operation: str, reason: str) -> Measurement:
    return Measurement(operation, "SKIPPED", [], reason)


def print_table(items: list[Measurement]) -> None:
    headers = ("Operation", "Status", "Avg ms", "Median ms", "Samples", "Details")
    rows = []
    for item in items:
        rows.append((
            item.operation,
            item.status,
            f"{item.average_ms:.1f}" if item.average_ms is not None else "—",
            f"{item.median_ms:.1f}" if item.median_ms is not None else "—",
            str(len(item.samples_ms)),
            item.detail.replace("|", "/"),
        ))
    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))]
    fmt = " | ".join("{:<" + str(width) + "}" for width in widths)
    print(fmt.format(*headers))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(fmt.format(*row))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--image", type=Path, default=DEFAULT_IMAGE)
    parser.add_argument("--manual-query", default="312-5620")
    args = parser.parse_args()

    if args.runs < 1 or args.runs > 10:
        parser.error("--runs must be between 1 and 10")

    base = args.base_url.rstrip("/")
    results: list[Measurement] = []
    with httpx.Client(base_url=base, timeout=20.0) as client:
        health_response = client.get("/health")
        health_response.raise_for_status()
        health = health_response.json()
        print(
            "Configuration: "
            f"vision_provider={health.get('vision_provider')}, "
            f"vision_key_configured={bool(health.get('vision_ready'))}, "
            f"chat_provider={health.get('chat_provider')}, "
            f"chat_key_configured={bool(health.get('chat_ready'))}, "
            f"manual_documents={health.get('manual_documents')}, "
            f"manual_chunks={health.get('manual_chunks')}"
        )
        print("Note: readiness indicates configured credentials, not a successful live provider call.")

        if health.get("vision_ready") is True:
            if args.image.is_file():
                image_data = base64.b64encode(args.image.read_bytes()).decode("ascii")
                results.append(measure(
                    client,
                    "identify (VLM)",
                    "POST",
                    "/api/v1/chat",
                    runs=args.runs,
                    json_body={
                        "message": "حدد القطعة من الصورة",
                        "image_base64": "data:image/jpeg;base64," + image_data,
                        "mode": "identify",
                    },
                    timeout=180.0,
                ))
            else:
                results.append(skipped("identify (VLM)", f"Image file not found: {args.image}"))
        else:
            results.append(skipped(
                "identify (VLM)",
                "No configured vision-provider key reported by /health; provider call was not made.",
            ))

        if health.get("chat_ready") is True:
            results.append(measure(
                client,
                "ask (chat provider)",
                "POST",
                "/api/v1/chat",
                runs=args.runs,
                json_body={
                    "message": "اشرح باختصار وظيفة مساعد الصيانة الصناعي دون إعطاء تعليمات صيانة.",
                    "mode": "auto",
                },
                timeout=120.0,
            ))
        else:
            results.append(skipped(
                "ask (chat provider)",
                "No configured chat-provider key reported by /health; provider call was not made.",
            ))

        if health.get("manual_chunks", 0) <= 0:
            results.append(skipped(
                "manual search (BM25)",
                "No indexed manual chunks are currently loaded in this runtime.",
            ))
        elif health.get("auth_required") is True:
            results.append(skipped(
                "manual search (BM25)",
                "Authentication is required; no authenticated session was supplied to this measurement run.",
            ))
        else:
            results.append(measure(
                client,
                "manual search (BM25)",
                "GET",
                "/api/v1/manuals/search",
                runs=args.runs,
                params={"q": args.manual_query, "limit": 5},
                timeout=30.0,
            ))

    print()
    print_table(results)
    if any(item.status in {"FAILED", "HTTP_ERROR", "APP_ERROR"} for item in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
