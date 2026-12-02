from __future__ import annotations

import pytest

from app.adapters.vision.base import VisionResult
from app.deps import get_chat_service


@pytest.mark.parametrize(
    ("provider_error", "expected_code", "retryable"),
    [
        ("vision_provider_error: http_401", "vision_provider_auth_failed", False),
        ("vision_provider_error: http_403", "vision_provider_access_denied", False),
        ("vision_provider_error: http_404", "vision_model_endpoint_unavailable", False),
        ("vision_provider_error: http_429", "vision_provider_rate_limited", True),
        ("vision_provider_http_503", "vision_provider_unavailable", True),
        ("vision_provider_timeout", "vision_provider_timeout", True),
        ("provider_empty_content", "vision_provider_invalid_response", True),
    ],
)
def test_image_provider_failure_is_reported_as_service_error(
    client, monkeypatch, provider_error, expected_code, retryable
):
    service = get_chat_service()

    async def failed_identification(*args, **kwargs):
        return None, VisionResult(
            part_number=None,
            confidence=0.0,
            provider="gemini:test-model",
            error=provider_error,
        )

    monkeypatch.setattr(service.assistant, "identify_from_image", failed_identification)

    response = client.post(
        "/api/v1/chat",
        json={
            "message": "حدد القطعة",
            "image_base64": "data:image/jpeg;base64,dGVzdA==",
            "mode": "identify",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["error"]["code"] == expected_code
    assert body["error"]["retryable"] is retryable
    assert body["abstained"] is False
    assert body["abstention"] is None
    assert body["message_ar"]
    assert "dGVzdA==" not in body["message_ar"]


def test_visual_no_match_remains_a_safe_abstention(client, monkeypatch):
    service = get_chat_service()

    async def no_visual_match(*args, **kwargs):
        return None, VisionResult(
            part_number=None,
            confidence=0.3,
            provider="gemini:test-model",
            error="no_match",
        )

    monkeypatch.setattr(service.assistant, "identify_from_image", no_visual_match)

    response = client.post(
        "/api/v1/chat",
        json={
            "message": "حدد القطعة",
            "image_base64": "data:image/jpeg;base64,dGVzdA==",
            "mode": "identify",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "abstained"
    assert body["abstained"] is True
    assert body["error"] is None
    assert body["abstention"] is not None
