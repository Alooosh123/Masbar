import pytest

from app.adapters.vision.cohere_vlm import CohereVisionAdapter
from app.adapters.vision.factory import build_vision_adapter
from app.adapters.vision.openai_vlm import OpenAIVisionAdapter
from app.core.config import Settings, get_settings
from app.knowledge.loader import load_knowledge_base


@pytest.fixture(scope="module")
def kb():
    return load_knowledge_base(get_settings().kb_dir)


def test_cohere_requires_a_key(kb):
    settings = Settings(vision_provider="cohere", cohere_api_key=None, vision_model=None)
    with pytest.raises(RuntimeError, match="COHERE_API_KEY"):
        build_vision_adapter(kb, settings)


def test_cohere_uses_provider_defaults(kb):
    settings = Settings(
        vision_provider="cohere",
        cohere_api_key="test-key",
        cohere_base_url="https://api.cohere.com/v2",
        vision_model=None,
    )
    adapter = build_vision_adapter(kb, settings)
    assert isinstance(adapter, CohereVisionAdapter)
    assert adapter.model == "command-a-vision-07-2025"
    assert adapter.base_url == "https://api.cohere.com/v2"


def test_openrouter_uses_openai_compatible_adapter(kb):
    settings = Settings(
        vision_provider="openrouter",
        openrouter_api_key="test-openrouter-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        vision_model="provider/vision-model",
        vision_timeout_seconds=17,
    )
    adapter = build_vision_adapter(kb, settings)
    assert isinstance(adapter, OpenAIVisionAdapter)
    assert adapter.api_key == "test-openrouter-key"
    assert adapter.base_url == "https://openrouter.ai/api/v1"
    assert adapter.model == "provider/vision-model"
    assert adapter.timeout_seconds == 17
    assert adapter.response_format is True


def test_openrouter_requires_a_key(kb):
    settings = Settings(
        vision_provider="openrouter",
        openrouter_api_key=None,
        vision_model="provider/vision-model",
    )
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        build_vision_adapter(kb, settings)


def test_openrouter_requires_a_model(kb):
    settings = Settings(
        vision_provider="openrouter",
        openrouter_api_key="test-openrouter-key",
        vision_model=None,
    )
    with pytest.raises(RuntimeError, match="VISION_MODEL"):
        build_vision_adapter(kb, settings)


def test_unknown_provider_fails_fast(kb):
    settings = Settings(vision_provider="not-a-provider", vision_model="some-model")
    with pytest.raises(RuntimeError, match="Unsupported VISION_PROVIDER"):
        build_vision_adapter(kb, settings)


def test_openrouter_parser_accepts_string_content():
    from app.adapters.vision.openai_vlm import _extract_model_json

    parsed, error = _extract_model_json({
        "choices": [{"message": {"content": '{\"part_number\":\"ABC-1\",\"confidence\":0.9}'}}],
    })
    assert error == ""
    assert parsed == {"part_number": "ABC-1", "confidence": 0.9}


def test_openrouter_parser_accepts_multipart_text_content():
    from app.adapters.vision.openai_vlm import _extract_model_json

    parsed, error = _extract_model_json({
        "choices": [{"message": {"content": [{"type": "text", "text": '{\"part_number\":null,\"confidence\":0.2}'}]}}],
    })
    assert error == ""
    assert parsed == {"part_number": None, "confidence": 0.2}


def test_openrouter_parser_reports_empty_content_distinctly():
    from app.adapters.vision.openai_vlm import _extract_model_json

    parsed, error = _extract_model_json({"choices": [{"message": {"content": None}}]})
    assert parsed is None
    assert error == "provider_empty_content"


def test_openrouter_parser_rejects_non_json_content():
    from app.adapters.vision.openai_vlm import _extract_model_json

    parsed, error = _extract_model_json({"choices": [{"message": {"content": "not json"}}]})
    assert parsed is None
    assert error == "invalid_provider_json"



def test_openrouter_vision_can_use_active_free_nvidia_multimodal_model(kb):
    settings = Settings(
        vision_provider="openrouter",
        openrouter_api_key="test-openrouter-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        vision_model="nvidia/nemotron-3.5-super-vl:free",
    )
    adapter = build_vision_adapter(kb, settings)

    assert isinstance(adapter, OpenAIVisionAdapter)
    assert adapter.provider_name == "openrouter"
    assert adapter.model == "nvidia/nemotron-3.5-super-vl:free"
    assert adapter.base_url == "https://openrouter.ai/api/v1"
    assert adapter.response_format is True


def test_vision_provider_402_is_reported_as_a_billing_or_credit_issue():
    from app.services.chat import _vision_provider_failure

    result = _vision_provider_failure("vision_provider_http_402")

    assert result is not None
    code, message, retryable = result
    assert code == "vision_provider_payment_required"
    assert "OpenRouter" in message
    assert "رصيد" in message
    assert "حد الإنفاق" in message
    assert "صيغة الطلب" not in message
    assert retryable is False


def test_vision_provider_400_remains_a_request_format_error():
    from app.services.chat import _vision_provider_failure

    result = _vision_provider_failure("vision_provider_http_400")

    assert result is not None
    code, message, retryable = result
    assert code == "vision_provider_request_rejected"
    assert "HTTP 400" in message
    assert retryable is False


def test_vision_provider_404_explains_unavailable_model_endpoint():
    from app.services.chat import _vision_provider_failure

    result = _vision_provider_failure("vision_provider_http_404")

    assert result is not None
    code, message, retryable = result
    assert code == "vision_model_endpoint_unavailable"
    assert "نقطة استدلال نشطة" in message
    assert "OpenRouter" in message
    assert retryable is False
