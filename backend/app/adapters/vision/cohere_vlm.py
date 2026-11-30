from __future__ import annotations

import json
import re

import httpx

from app.adapters.vision.base import VisionResult, clamp_box
from app.knowledge.loader import KnowledgeBase

SYSTEM_PROMPT = """أنت مساعد تحديد مكوّنات صناعية. حلّل الصورة فقط لتحديد المكوّن وقراءة علامات تعريفه.
قواعد صارمة:
1. اقرأ رقم القطعة والشركة والكتابات الظاهرة حرفيًا إن أمكن؛ لا تكمل المحارف غير المقروءة بالتخمين.
2. لا تضع part_number إلا عند وجود دليل تعريف قوي، مثل رقم مطابق مقروء حرفيًا أو علامة تعريف واضحة.
3. عند غياب الدليل الحاسم، لا تخمّن هوية نهائية: أعد part_number كسلسلة فارغة.
4. في candidate_part_numbers أعد حتى ثلاثة أرقام من قائمة المرشحين فقط، مرتبة حسب التشابه المرئي المدعوم (بنية الجسم، الموصلات، المنافذ، مواضع العلامات) مع النصوص المقروءة. هذه ترشيحات أولية وليست إثبات هوية.
5. إذا كانت الصورة لا تسمح حتى بترشيح معقول، أعد candidate_part_numbers فارغة.
6. لا تستنتج وظيفة المكوّن أو توافقه من الشكل، ولا تحول التشابه البصري إلى تأكيد.
7. افصل بين OCR المرئي وبين سجل قاعدة المعرفة؛ OCR وحده لا يثبت التوافق أو الاعتماد.
8. أعد JSON واحدًا فقط. لا تكتب تقريرًا بصريًا ولا تصف تفاصيل لا تخدم التعرف.
9. visible_markings يحتوي نصوصًا وأرقامًا مقروءة فعلًا، وobserved_part_number الرقم المقروء حرفيًا أو سلسلة فارغة.
10. manufacturer اسم الشركة المقروء على الملصق إن ظهر، وإلا سلسلة فارغة.
11. bounding_box إحداثيات نسبية من 0 إلى 1 أو [] عند عدم اليقين."""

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
        if not candidates:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=f"cohere:{self.model}",
                error="no_components_for_equipment",
            )

        candidate_lines = "\n".join(
            f"- {c.part_number} | {c.english_name} | {c.arabic_name}" for c in candidates
        )
        user_text = (
            f"سياق المعدة: {equipment_model or 'غير محدد؛ ابحث في جميع المرشحين'}\n"
            f"ملاحظة الفني: {hint or 'لا يوجد'}\n"
            f"قائمة المرشحين:\n{candidate_lines}\n"
            "اقرأ الوسم أولًا. إذا لم تكف الأدلة لتأكيد سجل، اترك part_number فارغًا لكن أعد حتى ثلاثة candidate_part_numbers من القائمة كترشيحات أولية عند وجود تشابه مرئي معقول. لا تخترع أرقامًا."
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
