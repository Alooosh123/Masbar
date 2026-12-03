from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.adapters.chat.http_utils import build_chat_endpoint, normalize_bearer_token
from app.core.config import Settings

logger = logging.getLogger(__name__)

_AUDIO_MIME_TO_FORMAT: dict[str, str] = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/flac": "flac",
    "audio/aac": "aac",
}

_EXT_TO_MIME: dict[str, tuple[str, str]] = {
    ".webm": ("audio/webm", "webm"),
    ".ogg": ("audio/ogg", "ogg"),
    ".mp4": ("audio/mp4", "mp4"),
    ".m4a": ("audio/mp4", "m4a"),
    ".mp3": ("audio/mpeg", "mp3"),
    ".wav": ("audio/wav", "wav"),
    ".flac": ("audio/flac", "flac"),
    ".aac": ("audio/aac", "aac"),
}

_SYSTEM_TRANSCRIPTION_PROMPT = (
    "استمع إلى هذا التسجيل الصوتي الفني باللغة العربية (بما في ذلك اللهجات العربية "
    "والمصطلحات الصناعية وأرقام القطع بالإنجليزية). انسخ الكلام المنطوق حرفيًا فقط "
    "دون أي شرح أو مقدمات أو علامات تنصيص. إذا لم يوجد كلام واضح أو كان التسجيل صامتًا "
    "فأعد نصًا فارغًا تمامًا."
)

_EMPTY_MARKERS = {"", "[silence]", "[no_speech]", "(صمت)", "صمت", "لا يوجد كلام"}


@dataclass(frozen=True)
class AsrResult:
    transcript: str
    language: str
    provider: str


class AsrError(RuntimeError):
    """Safe, localized error raised when speech-to-text fails or cannot proceed."""

    def __init__(self, code: str, message_ar: str, status_code: int = 503):
        super().__init__(message_ar)
        self.code = code
        self.message_ar = message_ar
        self.status_code = status_code


class VoiceAsrAdapter(Protocol):
    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str | None = None,
        filename: str | None = None,
        language: str = "ar",
        prompt: str | None = None,
    ) -> AsrResult: ...


def normalize_audio_metadata(
    content_type: str | None,
    filename: str | None,
) -> tuple[str, str, str]:
    """Validate audio format and return (mime_type, short_format, safe_filename)."""
    raw_mime = (content_type or "").split(";", 1)[0].strip().lower()
    if raw_mime in _AUDIO_MIME_TO_FORMAT:
        fmt = _AUDIO_MIME_TO_FORMAT[raw_mime]
        mime = "audio/webm" if raw_mime == "video/webm" else raw_mime
        ext = f".{fmt}"
        safe_name = f"recording{ext}"
        return mime, fmt, safe_name

    if raw_mime in {"", "application/octet-stream"} and filename:
        ext = Path(filename).suffix.lower()
        if ext in _EXT_TO_MIME:
            mime, fmt = _EXT_TO_MIME[ext]
            return mime, fmt, f"recording{ext}"

    raise AsrError(
        "unsupported_audio_format",
        "صيغة التسجيل الصوتي غير مدعومة. استخدم webm أو wav أو mp3 أو ogg أو m4a.",
        status_code=415,
    )


def _clean_transcript(text: str) -> str:
    cleaned = re.sub(r"^```(?:text|txt)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    cleaned = cleaned.strip().strip('"').strip("'").strip("«»").strip()
    if cleaned.lower() in _EMPTY_MARKERS:
        return ""
    return cleaned


def _validate_audio_bytes(
    audio_bytes: bytes,
    max_bytes: int,
    content_type: str | None,
    filename: str | None,
) -> tuple[str, str, str]:
    if not audio_bytes:
        raise AsrError("empty_audio", "التسجيل الصوتي فارغ.", status_code=422)
    if len(audio_bytes) > max_bytes:
        raise AsrError(
            "audio_too_large",
            "حجم التسجيل الصوتي يتجاوز الحد المسموح.",
            status_code=413,
        )
    return normalize_audio_metadata(content_type, filename)


def _raise_for_http_status(status: int, provider_label: str) -> None:
    if status in {401, 403}:
        raise AsrError(
            "asr_provider_auth_failed",
            f"تعذر التحقق من صلاحية خدمة التحويل الصوتي ({provider_label}).",
            status_code=503,
        )
    if status == 402:
        raise AsrError(
            "asr_provider_payment_required",
            f"تعذر التحويل الصوتي: رصيد أو حد الإنفاق في {provider_label} غير كافٍ.",
            status_code=503,
        )
    if status == 404:
        raise AsrError(
            "asr_model_not_found",
            f"نموذج التحويل الصوتي المحدد غير متاح لدى {provider_label}.",
            status_code=503,
        )
    if status == 429:
        raise AsrError(
            "asr_provider_rate_limited",
            "تم تجاوز حد الطلبات لخدمة التحويل الصوتي حاليًا. حاول بعد قليل أو اكتب سؤالك.",
            status_code=503,
        )
    raise AsrError(
        "asr_provider_unavailable",
        "تعذر تحويل التسجيل الصوتي حاليًا. حاول مرة أخرى أو اكتب سؤالك.",
        status_code=503,
    )


async def _post_asr_request(
    *,
    url: str,
    headers: dict[str, str],
    timeout_seconds: float,
    provider_label: str,
    json_payload: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                url,
                headers=headers,
                json=json_payload,
                files=files,
                data=data,
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "ASR provider %s returned HTTP %s",
            provider_label,
            exc.response.status_code,
        )
        _raise_for_http_status(exc.response.status_code, provider_label)
    except httpx.TimeoutException as exc:
        logger.warning("ASR provider %s timed out", provider_label)
        raise AsrError(
            "asr_provider_timeout",
            "انتهت مهلة خدمة التحويل الصوتي. حاول بتسجيل أقصر أو استخدم الكتابة.",
            status_code=504,
        ) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.warning("ASR provider %s request failed: %s", provider_label, type(exc).__name__)
        raise AsrError(
            "asr_provider_unavailable",
            "تعذر الاتصال بخدمة التحويل الصوتي حاليًا.",
            status_code=503,
        ) from exc

    if not isinstance(payload, dict):
        raise AsrError(
            "asr_provider_invalid_response",
            "استجابة خدمة التحويل الصوتي غير صالحة.",
            status_code=503,
        )
    return payload


class OpenAIAsrAdapter:
    """Speech-to-text via OpenAI-compatible /audio/transcriptions endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini-transcribe",
        timeout_seconds: float = 30.0,
        max_audio_bytes: int = 10 * 1024 * 1024,
    ):
        self.api_key = normalize_bearer_token(api_key)
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_audio_bytes = max_audio_bytes

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str | None = None,
        filename: str | None = None,
        language: str = "ar",
        prompt: str | None = None,
    ) -> AsrResult:
        mime, _, safe_name = _validate_audio_bytes(
            audio_bytes, self.max_audio_bytes, content_type, filename
        )
        if not self.api_key:
            raise AsrError("asr_provider_auth_failed", "مفتاح خدمة التحويل الصوتي غير صالح.")
        endpoint = build_chat_endpoint(self.base_url, "/audio/transcriptions")
        if endpoint is None:
            raise AsrError("asr_provider_unavailable", "عنوان خدمة التحويل الصوتي غير صالح.")

        form_data: dict[str, Any] = {
            "model": self.model,
            "language": (language or "ar").split("-")[0],
        }
        if prompt and prompt.strip():
            form_data["prompt"] = prompt.strip()[:400]

        payload = await _post_asr_request(
            url=endpoint,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout_seconds=self.timeout_seconds,
            provider_label="OpenAI",
            files={"file": (safe_name, audio_bytes, mime)},
            data=form_data,
        )
        transcript = _clean_transcript(str(payload.get("text") or ""))
        if not transcript:
            raise AsrError(
                "empty_transcript",
                "لم يتم التقاط كلام واضح في التسجيل. حاول التحدث بوضوح أو استخدم الكتابة.",
                status_code=422,
            )
        return AsrResult(transcript=transcript, language=language, provider=f"openai:{self.model}")


def _gemini_native_root(gemini_base_url: str) -> str:
    raw = (gemini_base_url or "https://generativelanguage.googleapis.com/v1beta/openai").strip().rstrip("/")
    if raw.endswith("/openai"):
        return raw[: -len("/openai")]
    return raw


class GeminiAsrAdapter:
    """Speech-to-text via Google Gemini native generateContent multimodal audio input."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai",
        model: str = "gemini-3.8-flash",
        timeout_seconds: float = 30.0,
        max_audio_bytes: int = 10 * 1024 * 1024,
    ):
        self.api_key = normalize_bearer_token(api_key)
        self.native_root = _gemini_native_root(base_url)
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_audio_bytes = max_audio_bytes

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str | None = None,
        filename: str | None = None,
        language: str = "ar",
        prompt: str | None = None,
    ) -> AsrResult:
        mime, _, _ = _validate_audio_bytes(
            audio_bytes, self.max_audio_bytes, content_type, filename
        )
        if not self.api_key:
            raise AsrError("asr_provider_auth_failed", "مفتاح Gemini غير صالح للتحويل الصوتي.")
        endpoint = build_chat_endpoint(self.native_root, f"/models/{self.model}:generateContent")
        if endpoint is None:
            raise AsrError("asr_provider_unavailable", "عنوان خدمة Gemini غير صالح.")

        instruction = _SYSTEM_TRANSCRIPTION_PROMPT
        if prompt and prompt.strip():
            instruction = f"{instruction}\nسياق إضافي: {prompt.strip()[:300]}"

        body = {
            "contents": [
                {
                    "parts": [
                        {"text": instruction},
                        {
                            "inlineData": {
                                "mimeType": mime,
                                "data": base64.b64encode(audio_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 600},
        }
        payload = await _post_asr_request(
            url=endpoint,
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
            timeout_seconds=self.timeout_seconds,
            provider_label="Gemini",
            json_payload=body,
        )
        candidates = payload.get("candidates")
        parts: list[str] = []
        if isinstance(candidates, list) and candidates:
            content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
            raw_parts = content.get("parts") if isinstance(content, dict) else None
            if isinstance(raw_parts, list):
                for part in raw_parts:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        parts.append(part["text"])
        transcript = _clean_transcript(" ".join(parts))
        if not transcript:
            raise AsrError(
                "empty_transcript",
                "لم يتم التقاط كلام واضح في التسجيل. حاول التحدث بوضوح أو استخدم الكتابة.",
                status_code=422,
            )
        return AsrResult(transcript=transcript, language=language, provider=f"gemini:{self.model}")


class OpenRouterAsrAdapter:
    """Speech-to-text via OpenRouter multimodal chat/completions input_audio."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        model: str = "google/gemini-2.5-flash",
        timeout_seconds: float = 30.0,
        max_audio_bytes: int = 10 * 1024 * 1024,
    ):
        self.api_key = normalize_bearer_token(api_key)
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_audio_bytes = max_audio_bytes

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str | None = None,
        filename: str | None = None,
        language: str = "ar",
        prompt: str | None = None,
    ) -> AsrResult:
        _, fmt, _ = _validate_audio_bytes(
            audio_bytes, self.max_audio_bytes, content_type, filename
        )
        if not self.api_key:
            raise AsrError("asr_provider_auth_failed", "مفتاح OpenRouter غير صالح للتحويل الصوتي.")
        endpoint = build_chat_endpoint(self.base_url, "/chat/completions")
        if endpoint is None:
            raise AsrError("asr_provider_unavailable", "عنوان خدمة OpenRouter غير صالح.")

        instruction = _SYSTEM_TRANSCRIPTION_PROMPT
        if prompt and prompt.strip():
            instruction = f"{instruction}\nسياق إضافي: {prompt.strip()[:300]}"

        body = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 600,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": instruction},
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": base64.b64encode(audio_bytes).decode("ascii"),
                                "format": fmt,
                            },
                        },
                    ],
                }
            ],
        }
        payload = await _post_asr_request(
            url=endpoint,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://misbar.app",
                "X-Title": "MISBAR Industrial Maintenance",
            },
            timeout_seconds=self.timeout_seconds,
            provider_label="OpenRouter",
            json_payload=body,
        )
        choices = payload.get("choices")
        raw_text = ""
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str):
                raw_text = content
            elif isinstance(content, list):
                raw_text = " ".join(
                    item.get("text", "")
                    for item in content
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                )
        transcript = _clean_transcript(raw_text)
        if not transcript:
            raise AsrError(
                "empty_transcript",
                "لم يتم التقاط كلام واضح في التسجيل. حاول التحدث بوضوح أو استخدم الكتابة.",
                status_code=422,
            )
        return AsrResult(
            transcript=transcript,
            language=language,
            provider=f"openrouter:{self.model}",
        )


def resolve_asr_provider(settings: Settings) -> str | None:
    """Resolve the active ASR provider name, or None when disabled/unconfigured."""
    provider = (settings.asr_provider or "").strip().lower()
    if provider in {"", "off", "none", "disabled"}:
        return None
    if provider == "auto":
        if normalize_bearer_token(settings.openai_api_key):
            return "openai"
        if normalize_bearer_token(settings.gemini_api_key):
            return "gemini"
        return None
    if provider == "openai" and normalize_bearer_token(settings.openai_api_key):
        return "openai"
    if provider == "gemini" and normalize_bearer_token(settings.gemini_api_key):
        return "gemini"
    if provider == "openrouter" and normalize_bearer_token(settings.openrouter_api_key):
        return "openrouter"
    return None


def asr_is_configured(settings: Settings) -> bool:
    return resolve_asr_provider(settings) is not None


def build_asr_adapter(settings: Settings) -> VoiceAsrAdapter | None:
    resolved = resolve_asr_provider(settings)
    if resolved == "openai" and settings.openai_api_key:
        return OpenAIAsrAdapter(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=settings.asr_model or settings.openai_asr_model,
            timeout_seconds=settings.asr_timeout_seconds,
            max_audio_bytes=settings.asr_max_audio_bytes,
        )
    if resolved == "gemini" and settings.gemini_api_key:
        return GeminiAsrAdapter(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
            model=settings.asr_model or settings.gemini_asr_model,
            timeout_seconds=settings.asr_timeout_seconds,
            max_audio_bytes=settings.asr_max_audio_bytes,
        )
    if resolved == "openrouter" and settings.openrouter_api_key:
        return OpenRouterAsrAdapter(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            model=settings.asr_model or settings.openrouter_asr_model,
            timeout_seconds=settings.asr_timeout_seconds,
            max_audio_bytes=settings.asr_max_audio_bytes,
        )
    return None
