from __future__ import annotations

from app.adapters.vision.cohere_vlm import CohereVisionAdapter
from app.adapters.vision.mock import MockVisionAdapter
from app.adapters.vision.openai_vlm import OpenAIVisionAdapter
from app.core.config import Settings
from app.knowledge.loader import KnowledgeBase

DEFAULT_VISION_MODELS = {
    "openai": "gpt-4o-mini",
    "cohere": "command-a-vision-07-2025",
}


def build_vision_adapter(kb: KnowledgeBase, settings: Settings):
    provider = settings.vision_provider.strip().lower()

    if provider == "mock":
        return MockVisionAdapter(kb)

    if provider not in {*DEFAULT_VISION_MODELS, "openrouter"}:
        raise RuntimeError(
            f"Unsupported VISION_PROVIDER={settings.vision_provider!r}. "
            "Use mock, openai, cohere, or openrouter."
        )

    model = settings.vision_model or DEFAULT_VISION_MODELS.get(provider)
    if provider == "openrouter":
        if not settings.openrouter_api_key:
            raise RuntimeError(
                "VISION_PROVIDER=openrouter but OPENROUTER_API_KEY is not set."
            )
        if not model:
            raise RuntimeError(
                "VISION_PROVIDER=openrouter requires VISION_MODEL to name an OpenRouter vision model."
            )
        return OpenAIVisionAdapter(
            kb=kb,
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            model=model,
            timeout_seconds=settings.vision_timeout_seconds,
            response_format=False,
        )

    if provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("VISION_PROVIDER=openai but OPENAI_API_KEY is not set.")
        return OpenAIVisionAdapter(
            kb=kb,
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=model or DEFAULT_VISION_MODELS[provider],
            timeout_seconds=settings.vision_timeout_seconds,
        )

    if provider == "cohere":
        if not settings.cohere_api_key:
            raise RuntimeError("VISION_PROVIDER=cohere but COHERE_API_KEY is not set.")
        return CohereVisionAdapter(
            kb=kb,
            api_key=settings.cohere_api_key,
            base_url=settings.cohere_base_url,
            model=model or DEFAULT_VISION_MODELS[provider],
            timeout_seconds=settings.vision_timeout_seconds,
        )

    raise RuntimeError(f"Unsupported VISION_PROVIDER={settings.vision_provider!r}.")
