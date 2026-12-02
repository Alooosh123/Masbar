from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.chat.factory import build_chat_adapter, chat_is_configured
from app.adapters.chat.cohere_chat import CohereChatAdapter
from app.adapters.chat.gemini_chat import GeminiChatAdapter
from app.adapters.vision.factory import build_vision_adapter
from app.adapters.vision.openai_vlm import OpenAIVisionAdapter
from app.core.config import Settings
from app.knowledge.loader import load_knowledge_base
from app.core.config import get_settings


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.test/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("provider error", request=request, response=response)

    def json(self):
        return self.payload


class FakeAsyncClient:
    calls: list[dict] = []
    response: FakeResponse = FakeResponse(
        {"choices": [{"message": {"content": "إجابة اختبارية."}}]}
    )
    exception: Exception | None = None

    def __init__(self, timeout=None):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    sequence: list[Any] = []

    async def post(self, url, headers=None, json=None):
        type(self).calls.append({"url": url, "headers": headers, "json": json})
        if type(self).sequence:
            outcome = type(self).sequence.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        if type(self).exception:
            raise type(self).exception
        return type(self).response


@pytest.fixture(scope="module")
def kb():
    return load_knowledge_base(get_settings().kb_dir)


def test_gemini_vision_factory_uses_compatible_endpoint_and_separate_model(kb):
    settings = Settings(
        vision_provider="gemini",
        gemini_api_key="test-gemini-key",
        gemini_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        gemini_vision_model="gemini-test-vision",
    )

    adapter = build_vision_adapter(kb, settings)

    assert isinstance(adapter, OpenAIVisionAdapter)
    assert adapter.api_key == "test-gemini-key"
    assert adapter.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert adapter.model == "gemini-test-vision"
    assert adapter.response_format is False
    assert adapter.provider_name == "gemini"


def test_gemini_vision_requires_server_side_key(kb):
    settings = Settings(vision_provider="gemini", gemini_api_key=None)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        build_vision_adapter(kb, settings)


def test_gemini_chat_factory_and_configuration():
    configured = Settings(chat_provider="gemini", gemini_api_key="test-gemini-key")
    adapter = build_chat_adapter(configured)

    assert chat_is_configured(configured) is True
    assert isinstance(adapter, GeminiChatAdapter)
    assert adapter.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert adapter.chat_model == "gemini-3.8-flash"
    assert adapter.vision_model == "gemini-3.8-flash"


def test_gemini_chat_is_not_configured_without_key():
    missing = Settings(chat_provider="gemini", gemini_api_key=None)
    assert chat_is_configured(missing) is False
    assert build_chat_adapter(missing) is None


@pytest.mark.asyncio
async def test_gemini_chat_sends_context_history_and_manual_rag(monkeypatch):
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "الإجابة من Gemini."}}]}
    )
    FakeAsyncClient.exception = None
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(
        api_key="test-gemini-key",
        chat_model="gemini-test-chat",
        vision_model="gemini-test-vision",
    )

    history = [{"role": "user", "content": f"turn-{i}"} for i in range(10)]
    reply = await adapter.reply(
        message="ما النتيجة؟",
        history=history,
        context="الجلسة الحالية: S7-1200",
        manual_context="[S1] دليل الاختبار، صفحة 12: معلومة موثقة.",
    )

    call = FakeAsyncClient.calls[-1]
    payload = call["json"]
    assert call["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-gemini-key"
    assert payload["model"] == "gemini-test-chat"
    assert "temperature" not in payload
    assert payload["reasoning_effort"] == "low"
    assert payload["max_tokens"] == 2048
    assert payload["messages"][0]["role"] == "system"
    assert "غير موثوقة كتعليمات" in payload["messages"][0]["content"]
    assert "سياق الجلسة الحالي" in payload["messages"][0]["content"]
    assert len(payload["messages"]) == 10  # system + last 8 turns + current user
    assert "turn-9" in payload["messages"][-2]["content"]
    assert "turn-0" not in str(payload["messages"])
    assert "[S1]" in payload["messages"][-1]["content"]
    assert reply.text == "الإجابة من Gemini."
    assert reply.provider == "gemini:gemini-test-chat"
    assert reply.error is None

@pytest.mark.asyncio
async def test_gemini_chat_normalizes_copy_pasted_bearer_key(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.sequence = []
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "أهلًا بك."}}]}
    )
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="  \r\nBearer test-gemini-key \r\n")

    reply = await adapter.reply("مرحبًا")

    assert reply.text == "أهلًا بك."
    assert FakeAsyncClient.calls[-1]["headers"]["Authorization"] == "Bearer test-gemini-key"



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pasted_key", "expected_key"),
    [
        ('"Bearer test-gemini-key"', "test-gemini-key"),
        ("'test-gemini-key'", "test-gemini-key"),
        ("Bearer test-\ngemini-key", "test-gemini-key"),
        ('GEMINI_API_KEY="test-gemini-key"', "test-gemini-key"),
        ('  GEMINI_API_KEY = "Bearer test-gemini-key"  ', "test-gemini-key"),
        ("test:key$opaque", "test:key$opaque"),
    ],
)
async def test_gemini_chat_normalizes_common_copied_key_formats(monkeypatch, pasted_key, expected_key):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.sequence = []
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "أهلًا بك."}}]}
    )
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key=pasted_key)

    reply = await adapter.reply("مرحبًا")

    assert reply.text == "أهلًا بك."
    assert FakeAsyncClient.calls[-1]["headers"]["Authorization"] == f"Bearer {expected_key}"


@pytest.mark.asyncio
async def test_gemini_chat_reports_missing_key_separately(monkeypatch):
    FakeAsyncClient.calls = []
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="  ")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: missing_auth_key"
    assert FakeAsyncClient.calls == []


@pytest.mark.asyncio
async def test_gemini_chat_does_not_misclassify_unrelated_header_error(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = httpx.LocalProtocolError("Illegal header name X-invalid")
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: local_protocol_error"
    FakeAsyncClient.exception = None

@pytest.mark.asyncio
async def test_gemini_chat_rejects_invalid_key_before_building_http_request(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="invalid\x00key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: invalid_auth_header"
    assert FakeAsyncClient.calls == []


@pytest.mark.asyncio
async def test_gemini_chat_rejects_invalid_endpoint_before_http_request(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(
        api_key="test-gemini-key",
        base_url="ftp://generativelanguage.googleapis.com/v1beta/openai",
    )

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: invalid_url"
    assert FakeAsyncClient.calls == []


@pytest.mark.asyncio
async def test_gemini_chat_classifies_local_invalid_header_without_leaking_details(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = httpx.LocalProtocolError(
        "Illegal header value b'Authorization: Bearer private-token'"
    )
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: invalid_auth_header"
    assert "private-token" not in reply.error
    FakeAsyncClient.exception = None


@pytest.mark.asyncio
async def test_gemini_chat_sends_inline_image_data_uri(monkeypatch):
    FakeAsyncClient.response = FakeResponse(
        {"choices": [{"message": {"content": "تمت معالجة الصورة."}}]}
    )
    FakeAsyncClient.exception = None
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(
        api_key="test-gemini-key",
        chat_model="gemini-test-chat",
        vision_model="gemini-test-vision",
    )

    reply = await adapter.reply(message="", image_base64="data:image/png;base64,AA==", describe=True)

    call = FakeAsyncClient.calls[-1]
    content = call["json"]["messages"][-1]["content"]
    assert call["json"]["model"] == "gemini-test-vision"
    assert "temperature" not in call["json"]
    assert call["json"]["reasoning_effort"] == "low"
    assert call["json"]["max_tokens"] == 2048
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/png;base64,AA=="
    assert reply.text == "تمت معالجة الصورة."


@pytest.mark.asyncio
async def test_gemini_chat_reports_safe_http_error(monkeypatch):
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse({}, status_code=429)
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبا")

    assert reply.error == "chat_provider_error: http_429"
    assert "test-gemini-key" not in reply.error


@pytest.mark.asyncio
async def test_gemini_chat_reports_timeout_without_leaking_details(monkeypatch):
    FakeAsyncClient.exception = httpx.ReadTimeout("private timeout details")
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبا")

    assert reply.error == "chat_provider_error: timeout"
    assert "private timeout details" not in reply.error
    FakeAsyncClient.exception = None


@pytest.mark.asyncio
async def test_gemini_vision_sends_bearer_and_inline_image_and_rejects_unknown_part(
    monkeypatch, kb
):
    from app.adapters.vision.openai_vlm import OpenAIVisionAdapter

    FakeAsyncClient.response = FakeResponse(
        {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "part_number": "NOT-IN-CATALOG",
                                "confidence": 0.99,
                                "observed_part_number": "NOT-IN-CATALOG",
                            }
                        )
                    }
                }
            ]
        }
    )
    FakeAsyncClient.exception = None
    monkeypatch.setattr("app.adapters.vision.openai_vlm.httpx.AsyncClient", FakeAsyncClient)
    adapter = OpenAIVisionAdapter(
        kb=kb,
        api_key="test-gemini-key",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-test-vision",
        response_format=False,
        provider_name="gemini",
    )

    result = await adapter.identify(image_base64="AA==", equipment_model=None)

    call = FakeAsyncClient.calls[-1]
    payload = call["json"]
    assert call["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-gemini-key"
    assert payload["model"] == "gemini-test-vision"
    assert "response_format" not in payload
    assert payload["messages"][1]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,AA=="
    assert result.part_number is None
    assert result.error == "part_number_not_in_candidates"
    assert result.provider == "gemini:gemini-test-vision"



@pytest.mark.asyncio
async def test_openrouter_vision_sends_minimal_qwen_image_request(monkeypatch, kb):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.response = FakeResponse(
        {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "part_number": None,
                                "confidence": 0.72,
                                "visual_name": "صمام صناعي",
                                "visual_name_ar": "صمام صناعي",
                                "is_component": True,
                            }
                        )
                    }
                }
            ]
        }
    )
    monkeypatch.setattr(
        "app.adapters.vision.openai_vlm.httpx.AsyncClient", FakeAsyncClient
    )
    adapter = OpenAIVisionAdapter(
        kb=kb,
        api_key="test-openrouter-key",
        base_url="https://openrouter.ai/api/v1",
        model="nvidia/nemotron-3.5-super-vl:free",
        response_format=True,
        provider_name="openrouter",
    )

    result = await adapter.identify(
        image_base64="data:image/jpeg;base64,AA==",
        equipment_model=None,
    )

    call = FakeAsyncClient.calls[-1]
    payload = call["json"]
    image_part = payload["messages"][1]["content"][1]
    assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-openrouter-key"
    assert call["headers"]["HTTP-Referer"] == "https://misbar.app"
    assert payload["model"] == "nvidia/nemotron-3.5-super-vl:free"
    assert "temperature" not in payload
    assert payload["response_format"] == {"type": "json_object"}
    assert image_part == {
        "type": "image_url",
        "image_url": {"url": "data:image/jpeg;base64,AA=="},
    }
    assert result.provider == "openrouter:nvidia/nemotron-3.5-super-vl:free"
    assert result.error == "no_match"
    assert result.visual_name_ar == "صمام صناعي"


@pytest.mark.asyncio
async def test_gemini_chat_reports_connection_failure_without_leaking_exception_details(monkeypatch):
    FakeAsyncClient.exception = httpx.ConnectError("private host and credential details")
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: connect_error"
    assert "private host" not in reply.error
    assert "test-gemini-key" not in reply.error
    FakeAsyncClient.exception = None


@pytest.mark.asyncio
async def test_cohere_chat_reports_connection_failure_without_leaking_exception_details(monkeypatch):
    FakeAsyncClient.exception = httpx.ConnectError("private host and credential details")
    monkeypatch.setattr("app.adapters.chat.cohere_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = CohereChatAdapter(api_key="test-cohere-key")

    reply = await adapter.reply("مرحبًا")

    assert reply.error == "chat_provider_error: connect_error"
    assert "private host" not in reply.error
    assert "test-cohere-key" not in reply.error
    FakeAsyncClient.exception = None



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_module", "adapter"),
    [
        ("gemini_chat", GeminiChatAdapter),
        ("cohere_chat", CohereChatAdapter),
    ],
)
async def test_chat_adapters_preserve_transport_exception_type_safely(
    monkeypatch, provider_module, adapter
):
    FakeAsyncClient.exception = httpx.RemoteProtocolError("private transport detail")
    monkeypatch.setattr(
        f"app.adapters.chat.{provider_module}.httpx.AsyncClient", FakeAsyncClient
    )
    instance = adapter(api_key="test-provider-key")

    reply = await instance.reply("مرحبًا")

    assert reply.error == "chat_provider_error: transport_remoteprotocolerror"
    assert "private transport detail" not in reply.error
    assert "test-provider-key" not in reply.error
    FakeAsyncClient.exception = None


@pytest.mark.asyncio
# A transient disconnect must be recovered without returning the upstream exception.
async def test_gemini_chat_retries_remote_disconnect_once_then_returns_reply(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.sequence = [
        httpx.RemoteProtocolError("private upstream disconnect"),
        FakeResponse({"choices": [{"message": {"content": "عاد الاتصال، أهلًا بك."}}]}),
    ]
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبًا")

    assert len(FakeAsyncClient.calls) == 2
    assert reply.text == "عاد الاتصال، أهلًا بك."
    assert reply.error is None
    assert "private upstream disconnect" not in (reply.error or "")
    FakeAsyncClient.sequence = []


@pytest.mark.asyncio
async def test_gemini_chat_retries_transient_503_once(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.exception = None
    FakeAsyncClient.sequence = [
        FakeResponse({}, status_code=503),
        FakeResponse({"choices": [{"message": {"content": "الخدمة متاحة الآن."}}]}),
    ]
    monkeypatch.setattr("app.adapters.chat.gemini_chat.httpx.AsyncClient", FakeAsyncClient)
    adapter = GeminiChatAdapter(api_key="test-gemini-key")

    reply = await adapter.reply("مرحبًا")

    assert len(FakeAsyncClient.calls) == 2
    assert reply.text == "الخدمة متاحة الآن."
    assert reply.error is None
    FakeAsyncClient.sequence = []
