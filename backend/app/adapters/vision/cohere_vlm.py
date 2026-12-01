from __future__ import annotations

import json
import re

import httpx

from app.adapters.vision.base import VisionResult, clamp_box
from app.knowledge.loader import KnowledgeBase

SYSTEM_PROMPT = """أنت محلل رؤية صناعية مفتوح النطاق لمسبار. حاول تحديد نوع كل مكوّن صناعي ظاهر حتى لو لم يكن في قائمة الكتالوج.
اقرأ الأرقام والشركة والنصوص الظاهرة حرفياً فقط ولا تخترع رقم قطعة أو طرازاً.
استخدم قائمة الكتالوج للمقارنة فقط. part_number يجب أن يكون رقماً موجوداً في القائمة ومطابقاً بأدلة مرئية قوية؛ وإلا اتركه فارغاً.
عند عدم وجود سجل مطابق، أعد visual_name وvisual_name_ar وcomponent_category وlikely_function وvisual_description وvisible_features لوصف ما يمكن تمييزه. لا تجزم بالوظيفة إذا لم تدعمها الصورة.
لا تخترع الشركة أو الطراز أو التوافق، ولا تستنتج التوافق مع معدة من الشكل.
is_component=true إذا كان جزءاً صناعياً، false إذا لم يكن كذلك، وnull عند عدم التأكد.
confidence تقدير ثقة وصف النوع المرئي وليس اعتماداً فنياً. افصل الوصف البصري عن بيانات قاعدة المعرفة.
أعد JSON فقط بالحقول المحددة في المخطط. لا تقدم خطوات صيانة أو مواصفات غير موثقة."""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "part_number": {
            "type": "string",
            "description": "Exact part number from the candidate list, or an empty string.",
        },
        "confidence": {
            "type": "number",
            "description": "Confidence between 0 and 1.",
        },
        "bounding_box": {
            "type": "array",
            "items": {"type": "number"},
            "description": "Normalized x1,y1,x2,y2 coordinates, or an empty array.",
        },
        "label": {"type": "string"},
        "observed_part_number": {"type": "string"},
        "manufacturer": {"type": "string"},
        "visible_markings": {"type": "array", "items": {"type": "string"}},
        "candidate_part_numbers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Up to three preliminary candidates selected only from the supplied catalog.",
        },
        "visual_name": {"type": "string"},
        "visual_name_ar": {"type": "string"},
        "component_category": {"type": "string"},
        "likely_function": {"type": "string"},
        "visual_description": {"type": "string"},
        "visible_features": {"type": "array", "items": {"type": "string"}},
        "is_component": {"type": ["boolean", "null"]},
    },
    "required": ["part_number", "confidence", "bounding_box", "label"],
    "additionalProperties": False,
}


class CohereVisionAdapter:
    """Grounded VLM classification through Cohere Chat v2 structured outputs."""

    def __init__(
        self,
        kb: KnowledgeBase,
        api_key: str,
        base_url: str = "https://api.cohere.com/v2",
        model: str = "command-a-vision-07-2025",
        timeout_seconds: float = 30.0,
    ):
        self.kb = kb
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    async def identify(
        self,
        image_base64: str | None,
        equipment_model: str | None,
        hint: str | None = None,
    ) -> VisionResult:
        if not image_base64:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=f"cohere:{self.model}",
                error="image_required",
            )

        candidates = self.kb.components_for(equipment_model) if equipment_model else list(self.kb.components.values())
        candidate_lines = "\n".join(
            f"- {c.part_number} | {c.english_name} | {c.arabic_name}" for c in candidates
        ) or "لا توجد سجلات مرشحة في الكتالوج لهذا السياق."
        user_text = (
            f"سياق المعدة: {equipment_model or 'غير محدد'}\n"
            f"ملاحظة الفني: {hint or 'لا يوجد'}\n"
            f"سجلات الكتالوج للمقارنة فقط:\n{candidate_lines}\n"
            "حدد المكوّن بصرياً حتى إن لم يوجد سجل له. لا تخترع رقم قطعة. أعد JSON فقط."
        )

        image_url = image_base64
        if not image_url.startswith("data:"):
            image_url = f"data:image/jpeg;base64,{image_url}"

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
            "response_format": {"type": "json_object", "schema": RESPONSE_SCHEMA},
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url}/chat",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except Exception as exc:  # pragma: no cover - network dependent
            error = f"vision_provider_error: {type(exc).__name__}"
            if isinstance(exc, httpx.HTTPStatusError):
                error = f"vision_provider_error: http_{exc.response.status_code}"
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=f"cohere:{self.model}",
                error=error,
            )

        try:
            content = _extract_text(data)
            parsed = json.loads(_strip_code_fences(content))
        except Exception:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=f"cohere:{self.model}",
                error="invalid_provider_json",
            )

        part_number = str(parsed.get("part_number") or "").strip()
        observed_part_number = str(parsed.get("observed_part_number") or "").strip() or None
        manufacturer = str(parsed.get("manufacturer") or "").strip() or None
        raw_markings = parsed.get("visible_markings")
        visible_markings = tuple(
            item.strip() for item in raw_markings if isinstance(item, str) and item.strip()
        ) if isinstance(raw_markings, list) else ()
        raw_features = parsed.get("visible_features")
        visible_features = tuple(
            item.strip()[:180] for item in raw_features
            if isinstance(item, str) and item.strip()
        )[:8] if isinstance(raw_features, list) else ()
        visual_name = str(parsed.get("visual_name") or parsed.get("label") or "").strip()[:160] or None
        visual_name_ar = str(parsed.get("visual_name_ar") or "").strip()[:160] or None
        component_category = str(parsed.get("component_category") or "").strip()[:120] or None
        likely_function = str(parsed.get("likely_function") or "").strip()[:500] or None
        visual_description = str(parsed.get("visual_description") or "").strip()[:900] or None
        is_component = parsed.get("is_component") if isinstance(parsed.get("is_component"), bool) else None
        allowed = {c.part_number.upper() for c in candidates}
        raw_candidates = parsed.get("candidate_part_numbers")
        candidate_part_numbers = tuple(
            dict.fromkeys(
                str(item).strip().upper()
                for item in raw_candidates
                if isinstance(item, str) and str(item).strip().upper() in allowed
            )
        )[:3] if isinstance(raw_candidates, list) else ()

        if not part_number:
            return VisionResult(
                part_number=None,
                confidence=_safe_confidence(parsed.get("confidence")),
                provider=f"cohere:{self.model}",
                error="no_match",
                observed_part_number=observed_part_number,
                manufacturer=manufacturer,
                visible_markings=visible_markings,
                candidate_part_numbers=candidate_part_numbers,
                visual_name=visual_name,
                visual_name_ar=visual_name_ar,
                component_category=component_category,
                likely_function=likely_function,
                visual_description=visual_description,
                visible_features=visible_features,
                is_component=is_component,
            )


        if part_number.upper() not in allowed:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=f"cohere:{self.model}",
                error="part_number_not_in_candidates",
                observed_part_number=observed_part_number,
                manufacturer=manufacturer,
                visible_markings=visible_markings,
                candidate_part_numbers=candidate_part_numbers,
                visual_name=visual_name,
                visual_name_ar=visual_name_ar,
                component_category=component_category,
                likely_function=likely_function,
                visual_description=visual_description,
                visible_features=visible_features,
                is_component=is_component,
            )

        label = parsed.get("label")
        return VisionResult(
            part_number=part_number.upper(),
            confidence=_safe_confidence(parsed.get("confidence")),
            bounding_box=clamp_box(parsed.get("bounding_box")),
            label=label.strip() if isinstance(label, str) and label.strip() else None,
            provider=f"cohere:{self.model}",
            observed_part_number=observed_part_number,
            manufacturer=manufacturer,
            visible_markings=visible_markings,
            candidate_part_numbers=candidate_part_numbers,
            visual_name=visual_name,
            visual_name_ar=visual_name_ar,
            component_category=component_category,
            likely_function=likely_function,
            visual_description=visual_description,
            visible_features=visible_features,
            is_component=is_component,
        )


def _extract_text(data: dict) -> str:
    content = data.get("message", {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return "".join(parts)
    return ""


def _safe_confidence(value: object) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _strip_code_fences(content: str) -> str:
    if not isinstance(content, str):
        return "{}"
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", content, flags=re.DOTALL)
    if match:
        return match.group(1)
    return content.strip()
