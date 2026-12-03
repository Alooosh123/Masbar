from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.adapters.voice.asr import AsrError
from app.core.config import get_settings
from app.deps import get_asr_adapter
from app.domain.api_models import VoiceTranscribeResponse

router = APIRouter(prefix="/api/v1", tags=["voice"])


@router.post("/voice/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_voice(
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
    prompt: str | None = Form(default=None),
) -> VoiceTranscribeResponse:
    """Transcribe an uploaded Arabic voice recording on the backend."""
    adapter = get_asr_adapter()
    if adapter is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "asr_unavailable",
                "message_ar": "خدمة تحويل الصوت إلى نص على الخادم غير مفعّلة حاليًا.",
            },
        )

    settings = get_settings()
    raw_audio = await file.read(settings.asr_max_audio_bytes + 1)
    await file.close()
    if len(raw_audio) > settings.asr_max_audio_bytes:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "audio_too_large",
                "message_ar": "حجم التسجيل الصوتي يتجاوز الحد المسموح.",
            },
        )

    try:
        result = await adapter.transcribe(
            raw_audio,
            content_type=file.content_type,
            filename=file.filename,
            language=(language or settings.asr_language).strip() or "ar",
            prompt=prompt,
        )
    except AsrError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message_ar": exc.message_ar},
        ) from exc

    return VoiceTranscribeResponse(
        transcript=result.transcript,
        language=result.language,
        provider=result.provider,
    )
