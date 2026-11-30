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
    """Return only claims relevant to the current question, preserving their status."""
    q = question.casefold()
    spec_terms = (
        "spec", "voltage", "resistance", "pressure", "pinout", "diagnos", "diagnostic",
        "repair", "remove", "install", "installing", "installation", "procedure", "maintenance", "failure", "symptom", "symptoms", "inspection",
        "torque", "safety", "failure", "symptom", "عزم", "سلامة", "فشل", "مواصفات", "فولت", "جهد", "مقاومة", "ضغط",
        "تشخيص", "فحص", "اصلاح", "إصلاح", "فك", "تركيب", "صيانة",
        "اجراء", "إجراء", "بعد التركيب", "بعد التثبيت",
    )
    app_terms = (
        "compat", "fitment", "application", "applies", "c15", "c6.4",
        "c6.6", "c9", "320d", "engine", "محرك", "يناسب", "توافق",
        "انطباق", "320",
    )
    identity_terms = (
        "identify", "identity", "name", "what is", "part number",
        "اسم", "ماهي", "ما هي", "رقم", "تعريف", "نوع", "ما هذه",
    )

    if any(term in q for term in spec_terms):
        selected = [
            c for c in data["claims"]
            if c["type"] in {"specification", "diagnostics", "procedure", "torque"}
        ]
        scope = "المواصفات أو التشخيص أو الإجراءات"
    elif any(term in q for term in app_terms):
        selected = [
            c for c in data["claims"]
            if c["type"] in {
                "equipment_application", "engine_application",
                "related_part", "pump_association",
            }
        ]
        scope = "التوافق والتطبيق"
    elif any(term in q for term in identity_terms):
        selected = [
            c for c in data["claims"]
            if "identity" in c["type"]
        ]
        scope = "هوية المكوّن"
    else:
        selected = []
        scope = "السؤال الحالي"

    status_ar = {
        "VERIFIED": "VERIFIED — موثّق",
        "PRELIMINARY": "PRELIMINARY — أولي",
        "UNVERIFIED": "UNVERIFIED — غير متحقق",
        "NOT_FOUND": "NOT FOUND — غير موجود في المصادر المتاحة",
        "NOT FOUND": "NOT FOUND — غير موجود في المصادر المتاحة",
    }
    lines = [f"نتيجة الأدلة للقطعة {TARGET_PART} — نطاق السؤال: {scope}."]
    if data.get("overall_status") == "CONFLICT_UNRESOLVED" and scope == "هوية المكوّن":
        lines.append("يوجد تعارض غير محسوم في هوية القطعة؛ لا توجد هوية OEM مؤكدة.")
    for claim in selected:
        status = status_ar.get(claim["status"], "UNVERIFIED — غير متحقق")
        source_type = claim.get("source_type") or "نوع المصدر غير محدد"
        source_title = claim.get("source_title") or "عنوان المصدر غير متاح"
        source_ref = claim.get("source_reference")
        source = f"؛ المرجع: {source_ref}" if source_ref else "؛ لا يوجد رابط أو مرجع مستقل مسجل"
        conflict = "؛ علامة التعارض: نعم" if claim.get("conflict_group") else ""
        notes = f"؛ ملاحظة التحقق: {claim['notes']}" if claim.get("notes") else ""
        lines.append(
            f"• {claim['claim']} — {status}؛ نوع المصدر: {source_type}؛ {source_title}{source}{conflict}{notes}"
        )
    if not selected:
        lines.append("NOT FOUND — لم يُعثر على سجل يدعم هذا النوع من الأسئلة.")
    if scope == "هوية المكوّن" and data.get("overall_status") == "CONFLICT_UNRESOLVED":
        lines.append("لا يجوز اختيار أحد المرشحين كهوية نهائية قبل مطابقته مع مصدر OEM.")
    lines.append("لا تُرقَّ أي معلومة إلى VERIFIED دون دليل OEM مطابق ومراجعة موثقة.")
    return "\n".join(lines)
