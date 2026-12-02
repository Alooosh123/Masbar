from __future__ import annotations

import httpx
import pytest

from app.adapters.chat.openrouter_chat import OpenRouterChatAdapter


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("provider error", request=request, response=response)

    def json(self):
        return self.payload


class FakeAsyncClient:
    calls: list[dict] = []
    response = FakeResponse({"choices": [{"message": {"content": "أهلًا بك."}}]})
    exception: Exception | None = None

    def __init__(self, timeout=None):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).calls.append({"url": url, "headers": headers, "json": json})
        if type(self).exception:
            raise type(self).exception
        return type(self).response


@pytest.mark.asyncio
async def test_openrouter_chat_sends_standard_openai_compatible_request(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "أهلًا، كيف أساعدك؟"}}]}
    )
    monkeypatch.setattr(
        "app.adapters.chat.openrouter_chat.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenRouterChatAdapter(
        api_key="test-openrouter-key",
        chat_model="qwen/qwen3.8-27b",
    )

    reply = await adapter.reply("مرحبًا")

    call = FakeAsyncClient.calls[-1]
    payload = call["json"]
    assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-openrouter-key"
    assert call["headers"]["HTTP-Referer"] == "https://misbar.app"
    assert call["headers"]["X-Title"] == "MISBAR Industrial Maintenance"
    assert payload["model"] == "qwen/qwen3.8-27b"
    assert payload["max_tokens"] == 2048
    assert "reasoning_effort" not in payload
    assert "temperature" not in payload
    assert reply.text == "أهلًا، كيف أساعدك؟"
    assert reply.provider == "openrouter:qwen/qwen3.8-27b"
    assert reply.error is None


@pytest.mark.asyncio
async def test_openrouter_chat_preserves_history_context_and_manual_sources(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "إجابة موثقة للاختبار."}}]}
    )
    monkeypatch.setattr(
        "app.adapters.chat.openrouter_chat.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenRouterChatAdapter(api_key="test-openrouter-key")
    history = [{"role": "user", "content": f"turn-{i}"} for i in range(10)]

    reply = await adapter.reply(
        message="ما النتيجة؟",
        history=history,
        context="المعدة الحالية: S7-1200",
        manual_context="[S1] دليل الاختبار، الصفحة 12.",
    )

    messages = FakeAsyncClient.calls[-1]["json"]["messages"]
    assert len(messages) == 10
    assert "سياق الجلسة الحالي" in messages[0]["content"]
    assert "turn-9" in messages[-2]["content"]
    assert "turn-0" not in str(messages)
    assert "[S1]" in messages[-1]["content"]
    assert reply.error is None


@pytest.mark.asyncio
async def test_openrouter_chat_sends_base64_image_as_image_url(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "تظهر قطعة صناعية."}}]}
    )
    monkeypatch.setattr(
        "app.adapters.chat.openrouter_chat.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenRouterChatAdapter(
        api_key="test-openrouter-key",
        chat_model="qwen/qwen3.8-27b",
        vision_model="qwen/qwen3.8-27b",
    )

    reply = await adapter.reply(
        message="صف الصورة",
        image_base64="data:image/png;base64,AA==",
        describe=True,
    )

    user_content = FakeAsyncClient.calls[-1]["json"]["messages"][-1]["content"]
    assert user_content[0] == {"type": "text", "text": "صف الصورة"}
    assert user_content[1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,AA=="},
    }
    assert FakeAsyncClient.calls[-1]["json"]["model"] == "qwen/qwen3.8-27b"
    assert reply.text == "تظهر قطعة صناعية."


@pytest.mark.asyncio
async def test_openrouter_chat_returns_safe_http_error_without_provider_body(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse(
        {"error": {"message": "private diagnostic body"}},
        status_code=400,
    )
    monkeypatch.setattr(
        "app.adapters.chat.openrouter_chat.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenRouterChatAdapter(api_key="test-openrouter-key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: http_400"
    assert "private diagnostic body" not in (reply.error or "")
    assert "test-openrouter-key" not in (reply.error or "")


@pytest.mark.asyncio
async def test_openrouter_chat_does_not_send_when_key_is_missing(monkeypatch):
    FakeAsyncClient.calls = []
    monkeypatch.setattr(
        "app.adapters.chat.openrouter_chat.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenRouterChatAdapter(api_key="")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: missing_auth_key"
    assert FakeAsyncClient.calls == []
