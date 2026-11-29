from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CLAIMS_PATH = PROJECT_ROOT / "data" / "validation" / "312-5620-claims.json"
TARGET_PART = "312-5620"


def load_claims(path: Path = CLAIMS_PATH) -> dict[str, Any] | None:
    """Load a structured validation record; return None when unavailable or invalid."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("part_number") != TARGET_PART:
        return None
    claims = data.get("claims")
    rules = data.get("answer_rules")
    if not isinstance(claims, list) or not claims or not isinstance(rules, list):
        return None
    allowed = {"VERIFIED", "PRELIMINARY", "UNVERIFIED", "NOT_FOUND"}
    for item in claims:
        if not isinstance(item, dict) or item.get("status") not in allowed:
            return None
        if not isinstance(item.get("claim"), str) or not isinstance(item.get("type"), str):
            return None
    return data


def format_claim_answer(data: dict[str, Any], question: str) -> str:
    claims = data["claims"]
    q = question.casefold()
    normalized = q.replace("c15 acert", "c15").replace("caterpillar", "cat")
    spec_terms = ("spec", "resistance", "diagnostic", "diagnostics", "repair", "remove", "installation", "procedure", "maintenance", "torque", "عزم", "مواصفات", "مقاومه", "مقاومة", "تشخيص", "فحص", "اصلاح", "إصلاح", "فك", "تركيب", "صيانة", "اجراء", "إجراء")
    app_terms = ("compat", "fitment", "application", "applies", "c15", "c6.4", "c6.6", "c9", "320d", "محرك", "يناسب", "توافق", "انطباق", "320")
    identity_terms = ("what", "identify", "identity", "name", "part", "اسم", "ماهي", "ما هي", "رقم", "تعريف", "نوع")
    if any(term in normalized for term in spec_terms):
        selected = [c for c in claims if c["type"] in {"specification", "diagnostics", "procedure", "torque"}]
    elif any(term in normalized for term in app_terms):
        selected = [c for c in claims if c["type"] in {"equipment_application", "engine_application", "related_part", "pump_association"}]
    elif any(term in normalized for term in identity_terms):
        selected = [c for c in claims if "identity" in c["type"]]
    else:
        selected = claims

    status_ar = {
        "VERIFIED": "موثّق",
        "PRELIMINARY": "أولي — غير مؤكد",
        "UNVERIFIED": "غير متحقق",
        "NOT_FOUND": "غير موجود في المصادر المتاحة",
    }
    lines = [
        f"نتيجة التحقق المعرفي للقطعة {TARGET_PART}: {data.get('overall_status', 'CONFLICT_UNRESOLVED')}",
        "تنبيه: يوجد تعارض في هوية القطعة؛ لا توجد هوية OEM مؤكدة. لا تستخدم هذه المعلومات لاتخاذ قرار صيانة.",
    ]
    for claim in selected:
        ref = claim.get("source_reference")
        source = f"؛ المرجع: {ref}" if ref else "؛ لا يوجد رابط/مرجع مصدر مستقل مسجل"
        lines.append(f"• {claim['claim']} — {status_ar[claim['status']]}{source}")
    if not selected:
        lines.append("لم توجد ادعاءات مطابقة لهذا النوع من السؤال.")
    lines.extend([
        "المتعارضون في الهوية: Fuel Injection Actuator Control Valve (السجل السابق/C15 ACERT)، Solenoid/Pump Solenoid Valve (مرشح أولي)، وC9 Common Rail Injector (ادعاء غير متحقق).",
        "لا يجوز ترقية أي ادعاء إلى VERIFIED دون مرجع OEM مطابق ومراجعة موثقة.",
    ])
    return "\n".join(lines)
