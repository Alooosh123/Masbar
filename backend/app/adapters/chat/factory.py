from __future__ import annotations

from app.adapters.chat.cohere_chat import CohereChatAdapter
from app.adapters.chat.gemini_chat import GeminiChatAdapter
from app.adapters.chat.openrouter_chat import OpenRouterChatAdapter
from app.core.config import Settings


def chat_is_configured(settings: Settings) -> bool:
    provider = (settings.chat_provider or "").strip().lower()
    if provider == "cohere":
        return bool(settings.cohere_api_key)
    if provider == "gemini":
        return bool(settings.gemini_api_key)
    if provider == "openrouter":
        return bool(settings.openrouter_api_key)
    return False


def build_chat_adapter(settings: Settings) -> CohereChatAdapter | GeminiChatAdapter | OpenRouterChatAdapter | None:
    """Build the configured general-conversation adapter, or None when disabled."""

    provider = (settings.chat_provider or "").strip().lower()
    if provider in {"", "off", "none", "disabled"}:
        return None
    if provider == "cohere":
        if not settings.cohere_api_key:
            return None
        return CohereChatAdapter(
            api_key=settings.cohere_api_key,
            base_url=settings.cohere_base_url,
            chat_model=settings.chat_model,
            vision_model=settings.cohere_vision_model,
            timeout_seconds=settings.chat_timeout_seconds,
        )
    if provider == "gemini":
        if not settings.gemini_api_key:
            return None
        return GeminiChatAdapter(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
            chat_model=settings.gemini_chat_model,
            vision_model=settings.gemini_vision_model,
            timeout_seconds=settings.chat_timeout_seconds,
        )
    if provider == "openrouter":
        if not settings.openrouter_api_key:
            return None
        return OpenRouterChatAdapter(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            chat_model=settings.chat_model,
            vision_model=settings.vision_model or settings.chat_model,
            timeout_seconds=settings.chat_timeout_seconds,
        )
    return None
