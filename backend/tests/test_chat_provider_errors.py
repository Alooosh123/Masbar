from __future__ import annotations

from app.adapters.chat.cohere_chat import ChatReply
from app.deps import get_chat_service


class FailedProvider:
    async def reply(self, **kwargs):
        return ChatReply(
            text="",
            provider="fake",
            error="chat_provider_error: http_503",
        )


def test_general_chat_provider_outage_is_service_error_not_safe_abstention(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", FailedProvider())

    response = client.post("/api/v1/chat", json={"message": "مرحبا، كيف حالك؟"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["error"]["code"] == "chat_provider_unavailable"
    assert body["error"]["retryable"] is True
    assert body["abstained"] is False
    assert body["abstention"] is None
    assert "تعذر الاتصال" in body["message_ar"]


def test_general_chat_missing_provider_is_configuration_error_not_abstention(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", None)

    response = client.post("/api/v1/chat", json={"message": "أهلاً"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["error"]["code"] == "chat_provider_not_configured"
    assert body["error"]["retryable"] is False
    assert body["abstained"] is False
    assert body["abstention"] is None
