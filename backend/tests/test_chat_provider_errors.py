from __future__ import annotations

import pytest

from app.adapters.chat.cohere_chat import ChatReply
from app.deps import get_chat_service


class FailedProvider:
    def __init__(self, error: str):
        self.error = error

    async def reply(self, **kwargs):
        return ChatReply(text="", provider="fake", error=self.error)


def test_general_chat_provider_outage_is_service_error_not_safe_abstention(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", FailedProvider("chat_provider_error: http_503"))

    response = client.post("/api/v1/chat", json={"message": "مرحبا، كيف حالك؟"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["error"]["code"] == "chat_provider_unavailable"
    assert body["error"]["retryable"] is True
    assert "503" in body["message_ar"]
    assert body["abstained"] is False
    assert body["abstention"] is None


@pytest.mark.parametrize(
    ("status_code", "expected_code", "retryable"),
    [
        (400, "chat_provider_request_rejected", False),
        (401, "chat_provider_auth_failed", False),
        (403, "chat_provider_access_denied", False),
        (404, "chat_model_not_found", False),
        (429, "chat_provider_rate_limited", True),
        (502, "chat_provider_unavailable", True),
    ],
)
def test_general_chat_provider_http_failures_are_actionable(
    client, monkeypatch, status_code, expected_code, retryable
):
    service = get_chat_service()
    monkeypatch.setattr(
        service,
        "chat",
        FailedProvider(f"chat_provider_error: http_{status_code}"),
    )

    response = client.post("/api/v1/chat", json={"message": "أهلاً"})
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "error"
    assert body["error"]["code"] == expected_code
    assert body["error"]["retryable"] is retryable
    assert body["abstained"] is False
    assert body["abstention"] is None
    assert "fake" not in body["message_ar"]
    assert "secret" not in body["message_ar"]


def test_general_chat_timeout_is_reported_separately(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", FailedProvider("chat_provider_error: timeout"))

    response = client.post("/api/v1/chat", json={"message": "مرحبا"})
    body = response.json()

    assert body["error"]["code"] == "chat_provider_timeout"
    assert body["error"]["retryable"] is True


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


@pytest.mark.parametrize(
    ("provider_error", "expected_code"),
    [
        ("chat_provider_error: connect_error", "chat_provider_connection_failed"),
        ("chat_provider_error: protocol_error", "chat_provider_transport_failed"),
        ("chat_provider_error: invalid_response", "chat_provider_invalid_response"),
        ("chat_provider_error: unexpected_runtimeerror", "chat_provider_internal_error"),
    ],
)
def test_general_chat_reports_transport_and_parsing_failures_separately(
    client, monkeypatch, provider_error, expected_code
):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", FailedProvider(provider_error))

    response = client.post("/api/v1/chat", json={"message": "مرحبًا"})
    body = response.json()

    assert response.status_code == 200
    assert body["error"]["code"] == expected_code
    assert body["error"]["retryable"] is True
    assert "secret" not in body["message_ar"].lower()


@pytest.mark.parametrize(
    ("provider_error", "expected_code", "retryable"),
    [
        ("chat_provider_error: transport_remoteprotocolerror", "chat_provider_remote_disconnected", True),
        ("chat_provider_error: transport_readerror", "chat_provider_response_interrupted", True),
        ("chat_provider_error: transport_writeerror", "chat_provider_request_send_failed", True),
        ("chat_provider_error: transport_proxyerror", "chat_provider_proxy_failed", True),
        ("chat_provider_error: proxy_error", "chat_provider_proxy_failed", True),
        ("chat_provider_error: invalid_url", "chat_provider_invalid_endpoint", False),
        ("chat_provider_error: invalid_auth_header", "chat_provider_invalid_auth_header", False),
        ("chat_provider_error: proxy_auth_header", "chat_provider_proxy_header_failed", False),
        ("chat_provider_error: missing_auth_key", "chat_provider_missing_auth_key", False),
        ("chat_provider_error: local_protocol_error", "chat_provider_request_protocol_failed", True),
        ("chat_provider_error: proxy_auth_header", "chat_provider_proxy_header_failed", False),
        ("chat_provider_error: connection_closed", "chat_provider_connection_closed", True),
        ("chat_provider_error: decoding_error", "chat_provider_invalid_response", True),
        ("chat_provider_error: request_unsupportedprotocol", "chat_provider_invalid_endpoint", False),
    ],
)
def test_general_chat_exposes_specific_safe_transport_failure(
    client, monkeypatch, provider_error, expected_code, retryable
):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", FailedProvider(provider_error))

    response = client.post("/api/v1/chat", json={"message": "مرحبًا"})
    body = response.json()

    assert response.status_code == 200
    assert body["error"]["code"] == expected_code
    assert body["error"]["retryable"] is retryable
    assert "private" not in body["message_ar"].lower()
