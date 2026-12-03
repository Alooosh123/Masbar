import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.voice.asr import (
    AsrError,
    GeminiAsrAdapter,
    OpenAIAsrAdapter,
    OpenRouterAsrAdapter,
    asr_is_configured,
    build_asr_adapter,
    resolve_asr_provider,
)
from app.core.config import Settings, get_settings
from app.deps import reset_caches
from app.main import app


def _clear_provider_env(monkeypatch):
    for key in (
        "ASR_PROVIDER",
        "ASR_MODEL",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
        "AUTH_REQUIRED",
        "JWT_SECRET_KEY",
        "CORS_ORIGINS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_asr_auto_prefers_openai_then_gemini_and_ignores_openrouter_unless_explicit():
    no_keys = Settings(asr_provider="auto", openai_api_key=None, gemini_api_key=None, openrouter_api_key="or-key")
    assert resolve_asr_provider(no_keys) is None
    assert asr_is_configured(no_keys) is False
    assert build_asr_adapter(no_keys) is None

    gemini_only = Settings(asr_provider="auto", openai_api_key=None, gemini_api_key="gem-key")
    assert resolve_asr_provider(gemini_only) == "gemini"
    assert isinstance(build_asr_adapter(gemini_only), GeminiAsrAdapter)

    both = Settings(asr_provider="auto", openai_api_key="oa-key", gemini_api_key="gem-key")
    assert resolve_asr_provider(both) == "openai"
    assert isinstance(build_asr_adapter(both), OpenAIAsrAdapter)

    explicit_or = Settings(asr_provider="openrouter", openrouter_api_key="or-key")
    assert resolve_asr_provider(explicit_or) == "openrouter"
    assert isinstance(build_asr_adapter(explicit_or), OpenRouterAsrAdapter)

    disabled = Settings(asr_provider="off", openai_api_key="oa-key", gemini_api_key="gem-key")
    assert resolve_asr_provider(disabled) is None
    assert build_asr_adapter(disabled) is None


@pytest.mark.asyncio
async def test_openai_asr_posts_multipart_and_strips_codec_suffix(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"text": "  ما هو عزم مانع التسرب؟  "}

    class FakeClient:
        def __init__(self, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None, files=None, data=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["files"] = files
            captured["data"] = data
            return FakeResponse()

    monkeypatch.setattr("app.adapters.voice.asr.httpx.AsyncClient", FakeClient)

    adapter = OpenAIAsrAdapter(api_key="Bearer sk-test-123", base_url="https://api.openai.com/v1")
    result = await adapter.transcribe(
        b"RIFF....",
        content_type="audio/webm;codecs=opus",
        filename="mic.webm",
        language="ar-SA",
    )

    assert captured["url"] == "https://api.openai.com/v1/audio/transcriptions"
    assert captured["headers"]["Authorization"] == "Bearer sk-test-123"
    assert captured["data"]["language"] == "ar"
    assert captured["files"]["file"][0] == "recording.webm"
    assert captured["files"]["file"][2] == "audio/webm"
    assert result.transcript == "ما هو عزم مانع التسرب؟"
    assert result.provider == "openai:gpt-4o-mini-transcribe"


@pytest.mark.asyncio
async def test_gemini_asr_sends_inline_audio_and_rejects_empty_transcript(monkeypatch):
    captured = {}
    response_holder = SimpleNamespace(
        payload={"candidates": [{"content": {"parts": [{"text": "افتح الكاميرا"}]}}]}
    )

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return response_holder.payload

    class FakeClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None, files=None, data=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr("app.adapters.voice.asr.httpx.AsyncClient", FakeClient)

    adapter = GeminiAsrAdapter(api_key="gem-secret-key")
    result = await adapter.transcribe(b"\x1a\x45\xdf\xa3", content_type="audio/ogg")

    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
    assert captured["headers"]["x-goog-api-key"] == "gem-secret-key"
    assert captured["json"]["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "audio/ogg"
    assert result.transcript == "افتح الكاميرا"

    response_holder.payload = {"candidates": [{"content": {"parts": [{"text": "[SILENCE]"}]}}]}
    with pytest.raises(AsrError) as exc_info:
        await adapter.transcribe(b"\x1a\x45\xdf\xa3", content_type="audio/ogg")
    assert exc_info.value.code == "empty_transcript"
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_openrouter_asr_maps_auth_error_without_leaking_key(monkeypatch):
    class FakeClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None, files=None, data=None):
            req = httpx.Request("POST", url)
            resp = httpx.Response(401, request=req, text="secret-key-error")
            raise httpx.HTTPStatusError("unauthorized", request=req, response=resp)

    monkeypatch.setattr("app.adapters.voice.asr.httpx.AsyncClient", FakeClient)

    adapter = OpenRouterAsrAdapter(api_key="sk-or-secret-999")
    with pytest.raises(AsrError) as exc_info:
        await adapter.transcribe(b"audio-bytes", filename="clip.wav", content_type="application/octet-stream")
    assert exc_info.value.code == "asr_provider_auth_failed"
    assert "sk-or-secret-999" not in exc_info.value.message_ar
    assert "secret-key-error" not in exc_info.value.message_ar


def test_voice_transcribe_route_and_health_integration(monkeypatch):
    _clear_provider_env(monkeypatch)
    monkeypatch.setenv("ASR_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    get_settings.cache_clear()
    reset_caches()

    class StubAsr:
        async def transcribe(self, audio_bytes, **kwargs):
            from app.adapters.voice.asr import AsrResult
            return AsrResult(transcript="تحقق من صمام الأمان", language="ar", provider="gemini:stub")

    monkeypatch.setattr("app.api.routes.voice.get_asr_adapter", lambda: StubAsr())
    try:
        with TestClient(app) as client:
            health = client.get("/health").json()
            assert health["asr_ready"] is True
            assert health["asr_provider"] == "gemini"

            resp = client.post(
                "/api/v1/voice/transcribe",
                files={"file": ("voice.webm", b"webm-audio-data", "audio/webm")},
                data={"language": "ar"},
            )
            assert resp.status_code == 200
            assert resp.json() == {
                "transcript": "تحقق من صمام الأمان",
                "language": "ar",
                "provider": "gemini:stub",
            }
    finally:
        reset_caches()
        get_settings.cache_clear()


def test_voice_transcribe_route_returns_503_when_disabled(monkeypatch):
    _clear_provider_env(monkeypatch)
    monkeypatch.setenv("ASR_PROVIDER", "off")
    get_settings.cache_clear()
    reset_caches()
    try:
        with TestClient(app) as client:
            health = client.get("/health").json()
            assert health["asr_ready"] is False
            assert health["asr_provider"] == "disabled"

            resp = client.post(
                "/api/v1/voice/transcribe",
                files={"file": ("voice.webm", b"webm-audio-data", "audio/webm")},
            )
            assert resp.status_code == 503
            assert resp.json()["detail"]["code"] == "asr_unavailable"
    finally:
        reset_caches()
        get_settings.cache_clear()
