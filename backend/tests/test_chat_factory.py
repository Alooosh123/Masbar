from app.adapters.chat.cohere_chat import CohereChatAdapter
from app.adapters.chat.factory import build_chat_adapter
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
