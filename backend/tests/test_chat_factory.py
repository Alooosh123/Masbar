from app.adapters.chat.cohere_chat import CohereChatAdapter
from app.adapters.chat.factory import build_chat_adapter, chat_is_configured
from app.core.config import Settings


def test_openrouter_vision_model_is_not_passed_to_cohere_chat():
    settings = Settings(
        chat_provider="cohere",
        cohere_api_key="test-cohere-key",
        vision_provider="openrouter",
        vision_model="openai/gpt-4o-mini",
    )

    adapter = build_chat_adapter(settings)

    assert isinstance(adapter, CohereChatAdapter)
    assert adapter.vision_model == "command-a-plus-05-2026"
    assert adapter.vision_model != settings.vision_model


def test_cohere_vision_model_can_be_configured_independently():
    settings = Settings(
        chat_provider="cohere",
        cohere_api_key="test-cohere-key",
        vision_provider="openrouter",
        vision_model="openai/gpt-4o-mini",
        cohere_vision_model="command-a-vision-07-2025",
    )

    adapter = build_chat_adapter(settings)

    assert adapter is not None
    assert adapter.vision_model == "command-a-vision-07-2025"



def test_openrouter_chat_uses_shared_multimodal_model_and_key():
    from app.adapters.chat.openrouter_chat import OpenRouterChatAdapter
    from app.adapters.chat.factory import chat_is_configured

    settings = Settings(
        chat_provider="openrouter",
        openrouter_api_key="test-openrouter-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        chat_model="qwen/qwen3.8-27b",
        vision_model="qwen/qwen3.8-27b",
    )

    adapter = build_chat_adapter(settings)

    assert chat_is_configured(settings) is True
    assert isinstance(adapter, OpenRouterChatAdapter)
    assert adapter.base_url == "https://openrouter.ai/api/v1"
    assert adapter.chat_model == "qwen/qwen3.8-27b"
    assert adapter.vision_model == "qwen/qwen3.8-27b"


def test_openrouter_chat_requires_existing_openrouter_key():
    settings = Settings(chat_provider="openrouter", openrouter_api_key=None)

    assert chat_is_configured(settings) is False
    assert build_chat_adapter(settings) is None
