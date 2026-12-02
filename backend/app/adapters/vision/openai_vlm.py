from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.adapters.vision.base import VisionResult, clamp_box
from app.knowledge.loader import KnowledgeBase

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """أنت محلل رؤية صناعية مفتوح النطاق لمسبار. افحص الصورة وحاول التعرف على كل مكوّن صناعي ظاهر، حتى لو لم يكن مسجلاً في قائمة قاعدة المعرفة.
اقرأ أرقام القطع والشركة والكتابات الظاهرة حرفياً فقط؛ لا تكمل المحارف غير المقروءة ولا تخترع أرقاماً أو أسماء طرازات.
استخدم قائمة الكتالوج للمقارنة فقط. ضع part_number فقط إذا طابقت سجلاً من القائمة بأدلة مرئية قوية. إذا لم يطابق أي سجل، اترك part_number فارغاً ولا تعتبر غياب السجل سبباً للتوقف.
في حالة عدم وجود تطابق، قدّم visual_name وvisual_name_ar لنوع المكوّن الذي يمكن تمييزه بصرياً، وcomponent_category وlikely_function وvisual_description وvisible_features. اذكر الوظيفة فقط إذا كانت معروفة بدرجة معقولة من شكل الجزء/العلامات؛ وإلا اكتب أنها غير مؤكدة.
لا تدّعِ معرفة الشركة أو الطراز أو رقم القطعة إذا لم يظهر دليل مباشر. لا تستنتج توافقاً مع معدة أو محرك من الشكل.
أعد is_component=true فقط إذا كان الظاهر مكوّناً/جزءاً صناعياً، وfalse إذا لم يكن كذلك، وnull عند تعذر الحكم.
confidence هو تقدير ثقة النموذج في وصف النوع المرئي وليس اعتماداً فنياً أو إثبات توافق.
افصل بوضوح بين الوصف البصري وسجل قاعدة المعرفة. أعد JSON فقط بالحقول: part_number وconfidence وbounding_box وlabel وobserved_part_number وmanufacturer وvisible_markings وcandidate_part_numbers وvisual_name وvisual_name_ar وcomponent_category وlikely_function وvisual_description وvisible_features وis_component. لا تقدم تعليمات صيانة أو أرقام مواصفات غير مقروءة من الصورة."""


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
        provider_name: str = "openai-compatible",
    ):
        self.kb = kb
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.response_format = response_format
        self.provider_name = provider_name

    async def identify(
        self,
        image_base64: str | None,
        equipment_model: str | None,
        hint: str | None = None,
    ) -> VisionResult:
        provider = f"{self.provider_name}:{self.model}"
        if not image_base64:
            return VisionResult(part_number=None, confidence=0.0, provider=provider, error="image_required")

        candidates = self.kb.components_for(equipment_model) if equipment_model else list(self.kb.components.values())
        candidate_lines = "\n".join(
            f"- {c.part_number} | {c.english_name} | {c.arabic_name}" for c in candidates
        ) or "لا توجد سجلات مرشحة في الكتالوج لهذا السياق."
        user_text = (
            f"سياق المعدة: {equipment_model or 'غير محدد'}\n"
            f"ملاحظة الفني: {hint or 'لا يوجد'}\n"
            f"سجلات الكتالوج للمقارنة فقط:\n{candidate_lines}\n"
            "ابدأ بتحديد ما يظهر في الصورة بصرياً حتى لو لم يوجد في الكتالوج. "
            "لا تخترع رقم قطعة. أعد JSON صالحاً فقط."
        )
        image_url = image_base64
        if not image_url.startswith("data:"):
            image_url = f"data:image/jpeg;base64,{image_base64}"

        payload: dict[str, Any] = {
            "model": self.model,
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
        # OpenRouter and the selected Qwen model support JSON mode, but keep
        # the provider-independent request minimal and let the strict prompt
        # + parser validate the JSON response.
        if self.response_format:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if "openrouter.ai" in self.base_url:
            headers["HTTP-Referer"] = "https://misbar.app"
            headers["X-Title"] = "MISBAR Industrial Maintenance"

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            logger.warning("Vision provider returned HTTP %s for model %s", status, self.model)
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider,
                error=f"vision_provider_http_{status}",
            )
        except httpx.TimeoutException:
            logger.warning("Vision provider timed out for model %s", self.model)
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_timeout"
            )
        except (httpx.RequestError, ValueError):
            logger.warning("Vision provider request/JSON transport failed for model %s", self.model)
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_unavailable"
            )
        except Exception:
            logger.exception("Unexpected vision adapter failure for model %s", self.model)
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error="vision_provider_error"
            )

        parsed, parse_error = _extract_model_json(data)
        if parsed is None:
            # Log only structural metadata. Never log image data, prompts, keys, or model output.
            logger.warning(
                "Vision provider returned an unusable completion: model=%s error=%s finish_reason=%s choice_keys=%s",
                self.model,
                parse_error,
                _finish_reason(data),
                _choice_message_keys(data),
            )
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider, error=parse_error
            )

        observed_part_number = str(parsed.get("observed_part_number") or "").strip() or None
        manufacturer = str(parsed.get("manufacturer") or "").strip() or None
        raw_markings = parsed.get("visible_markings")
        visible_markings = tuple(item.strip() for item in raw_markings if isinstance(item, str) and item.strip()) if isinstance(raw_markings, list) else ()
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
        part_number = parsed.get("part_number")
        allowed = {c.part_number.upper() for c in candidates}
        raw_candidates = parsed.get("candidate_part_numbers")
        candidate_part_numbers = tuple(
            dict.fromkeys(
                str(item).strip().upper()
                for item in raw_candidates
                if isinstance(item, str) and str(item).strip().upper() in allowed
            )
        )[:3] if isinstance(raw_candidates, list) else ()
        if part_number is None or not str(part_number).strip():
            return VisionResult(
                part_number=None,
                confidence=_safe_confidence(parsed.get("confidence")),
                provider=provider,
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
        if str(part_number).strip().upper() not in allowed:
            logger.warning("Vision provider selected a part outside the allowed candidate set")
            return VisionResult(
                part_number=None, confidence=0.0, provider=provider,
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
            part_number=str(part_number).strip().upper(),
            confidence=_safe_confidence(parsed.get("confidence")),
            bounding_box=clamp_box(parsed.get("bounding_box")),
            label=label.strip() if isinstance(label, str) and label.strip() else None,
            provider=provider,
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


def _extract_model_json(data: Any) -> tuple[dict[str, Any] | None, str]:
    """Accept OpenAI-compatible string and multipart text content without trusting it."""
    try:
        choices = data["choices"]
        if not isinstance(choices, list) or not choices:
            return None, "provider_empty_choices"
        message = choices[0]["message"]
        if not isinstance(message, dict):
            return None, "provider_invalid_message"
        content = message.get("content")
        if isinstance(content, dict):
            content = content.get("text") or content.get("json")
        elif isinstance(content, list):
            text_parts = []
            for item in content:
                if isinstance(item, str):
                    text_parts.append(item)
                elif isinstance(item, dict):
                    text_value = item.get("text")
                    if isinstance(text_value, str):
                        text_parts.append(text_value)
                    elif isinstance(item.get("content"), str):
                        text_parts.append(item["content"])
            content = "\n".join(text_parts)
        if not isinstance(content, str) or not content.strip():
            return None, "provider_empty_content"
        decoded = json.loads(_strip_code_fences(content))
        if not isinstance(decoded, dict):
            return None, "invalid_provider_json"
        return decoded, ""
    except (KeyError, IndexError, TypeError):
        return None, "provider_invalid_response"
    except ValueError:
        return None, "invalid_provider_json"


def _finish_reason(data: Any) -> str:
    try:
        value = data["choices"][0].get("finish_reason")
        return str(value)[:40] if value is not None else "unknown"
    except (KeyError, IndexError, TypeError, AttributeError):
        return "unknown"


def _choice_message_keys(data: Any) -> list[str]:
    try:
        message = data["choices"][0]["message"]
        return sorted(str(key) for key in message.keys())[:12]
    except (KeyError, IndexError, TypeError, AttributeError):
        return []


def _safe_confidence(value: object) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _strip_code_fences(content: str) -> str:
    match = re.search(r"\x60\x60\x60(?:json)?\s*(\{.*\})\s*\x60\x60\x60", content, flags=re.DOTALL)
    if match:
        return match.group(1)
    return content.strip()
