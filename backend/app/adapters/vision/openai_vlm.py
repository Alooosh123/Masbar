from __future__ import annotations

import json
import re

import httpx

from app.adapters.vision.base import VisionResult, clamp_box
from app.knowledge.loader import KnowledgeBase

SYSTEM_PROMPT = """أنت محدد قطع غيار صناعي. مهمتك اختيار القطعة المطابقة من قائمة مرشحين فقط.
قواعد صارمة:
1. لا تخترع أي رقم قطعة غير موجود في القائمة.
2. إذا لم تكن القطعة واضحة أو لم تجد مطابقة، أعد part_number = null.
3. أعد JSON فقط دون أي نص إضافي بالشكل:
{"part_number": "..." أو null, "confidence": 0.0-1.0, "bounding_box": [x1,y1,x2,y2], "label": "..."}
حيث bounding_box إحداثيات نسبية من 0 إلى 1."""


class OpenAIVisionAdapter:
    """Grounded VLM classification against a closed candidate list."""

    def __init__(
        self,
        kb: KnowledgeBase,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout_seconds: float = 30.0,
        response_format: bool = True,
    ):
        self.kb = kb
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.response_format = response_format

    async def identify(
        self,
        image_base64: str | None,
        equipment_model: str,
        hint: str | None = None,
    ) -> VisionResult:
        provider = f"openai-compatible:{self.model}"
        if not image_base64:
            return VisionResult(part_number=None, confidence=0.0, provider=provider, error="image_required")

        candidates = self.kb.components_for(equipment_model)
        if not candidates:
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="no_components_for_equipment"
            )

        candidate_lines = "\n".join(
            f"- {c.part_number} | {c.english_name} | {c.arabic_name}" for c in candidates
        )
        user_text = (
            f"المعدة: {equipment_model}\n"
            f"ملاحظة الفني: {hint or 'لا يوجد'}\n"
            f"قائمة المرشحين:\n{candidate_lines}\n"
            "اختر القطعة الظاهرة في الصورة. أعد JSON صالحًا فقط."
        )
        image_url = image_base64
        if not image_url.startswith("data:"):
            image_url = f"data:image/jpeg;base64,{image_base64}"

        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                },
            ],
        }
        if self.response_format:
            payload["response_format"] = {"type": "json_object"}

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            # Do not return provider response bodies: they may contain sensitive data.
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=provider,
                error=f"vision_provider_http_{exc.response.status_code}",
            )
        except httpx.TimeoutException:
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_timeout"
            )
        except (httpx.RequestError, ValueError):
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_unavailable"
            )
        except Exception:
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_error"
            )

        try:
            content = data["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(
                    item.get("text", "") for item in content if isinstance(item, dict)
                )
            parsed = json.loads(_strip_code_fences(content))
            if not isinstance(parsed, dict):
                raise ValueError("provider response must be a JSON object")
        except (KeyError, IndexError, TypeError, ValueError):
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="invalid_provider_json"
            )

        part_number = parsed.get("part_number")
        if part_number is None:
            return VisionResult(
                part_number=None,
                confidence=_safe_confidence(parsed.get("confidence")),
                provider=provider,
                error="no_match",
            )

        allowed = {c.part_number.upper() for c in candidates}
        if str(part_number).strip().upper() not in allowed:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=provider,
                error="part_number_not_in_candidates",
            )

        label = parsed.get("label")
        return VisionResult(
            part_number=str(part_number).strip().upper(),
            confidence=_safe_confidence(parsed.get("confidence")),
            bounding_box=clamp_box(parsed.get("bounding_box")),
            label=label.strip() if isinstance(label, str) and label.strip() else None,
            provider=provider,
        )


def _safe_confidence(value: object) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _strip_code_fences(content: str) -> str:
    if not isinstance(content, str):
        return "{}"
    match = re.search(r"\x60\x60\x60(?:json)?\s*(\{.*\})\s*\x60\x60\x60", content, flags=re.DOTALL)
    if match:
        return match.group(1)
    return content.strip()
