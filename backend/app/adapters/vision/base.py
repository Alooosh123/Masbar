from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Sequence

if TYPE_CHECKING:
    from app.domain.kb import ComponentRecord


@dataclass
class VisionResult:
    part_number: str | None
    confidence: float
    bounding_box: tuple[float, float, float, float] | None = None
    label: str | None = None
    provider: str = "mock"
    error: str | None = None
    observed_part_number: str | None = None
    manufacturer: str | None = None
    visible_markings: tuple[str, ...] = ()
    candidate_part_numbers: tuple[str, ...] = ()
    visual_name: str | None = None
    visual_name_ar: str | None = None
    component_category: str | None = None
    likely_function: str | None = None
    visual_description: str | None = None
    visible_features: tuple[str, ...] = ()
    is_component: bool | None = None


def clamp_box(box: list[float] | tuple[float, ...] | None) -> tuple[float, float, float, float] | None:
    if not box or len(box) != 4:
        return None
    x1, y1, x2, y2 = (min(1.0, max(0.0, float(v))) for v in box)
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _safe_confidence(value: object) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _compact_code(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def _match_catalog_code(
    raw_value: str | None,
    exact_map: dict[str, str],
    compact_map: dict[str, str],
    *,
    allow_embedded: bool = False,
) -> str | None:
    if not raw_value:
        return None
    cleaned = raw_value.strip().upper()
    if cleaned in exact_map:
        return exact_map[cleaned]
    compact = _compact_code(cleaned)
    if compact in compact_map:
        return compact_map[compact]
    if allow_embedded and len(compact) >= 6:
        matches = [
            canonical
            for code_compact, canonical in compact_map.items()
            if len(code_compact) >= 6 and code_compact in compact
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def build_vision_result_from_parsed(
    parsed: dict[str, Any],
    candidates: Sequence[ComponentRecord],
    provider: str,
) -> VisionResult:
    """Normalize structured VLM output and match exact/OCR part codes without inventing IDs."""
    exact_map = {c.part_number.upper(): c.part_number.upper() for c in candidates}
    compact_map = {
        _compact_code(c.part_number): c.part_number.upper()
        for c in candidates
        if len(_compact_code(c.part_number)) >= 4
    }

    observed_part_number = str(parsed.get("observed_part_number") or "").strip() or None
    manufacturer = str(parsed.get("manufacturer") or "").strip() or None
    raw_markings = parsed.get("visible_markings")
    visible_markings = (
        tuple(item.strip() for item in raw_markings if isinstance(item, str) and item.strip())
        if isinstance(raw_markings, list)
        else ()
    )
    raw_features = parsed.get("visible_features")
    visible_features = (
        tuple(item.strip()[:180] for item in raw_features if isinstance(item, str) and item.strip())[:8]
        if isinstance(raw_features, list)
        else ()
    )
    visual_name = str(parsed.get("visual_name") or parsed.get("label") or "").strip()[:160] or None
    visual_name_ar = str(parsed.get("visual_name_ar") or "").strip()[:160] or None
    component_category = str(parsed.get("component_category") or "").strip()[:120] or None
    likely_function = str(parsed.get("likely_function") or "").strip()[:500] or None
    visual_description = str(parsed.get("visual_description") or "").strip()[:900] or None
    is_component = parsed.get("is_component") if isinstance(parsed.get("is_component"), bool) else None
    confidence = _safe_confidence(parsed.get("confidence"))

    raw_candidates = parsed.get("candidate_part_numbers")
    resolved_candidates: list[str] = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if isinstance(item, str):
                matched = _match_catalog_code(item, exact_map, compact_map)
                if matched:
                    resolved_candidates.append(matched)
    for ocr_source in (observed_part_number, *visible_markings[:6]):
        matched_ocr = _match_catalog_code(ocr_source, exact_map, compact_map, allow_embedded=True)
        if matched_ocr:
            resolved_candidates.append(matched_ocr)
    candidate_part_numbers = tuple(dict.fromkeys(resolved_candidates))[:3]

    raw_part = parsed.get("part_number")
    raw_part_text = str(raw_part).strip() if raw_part is not None else ""
    matched_part: str | None = None
    if raw_part_text:
        matched_part = _match_catalog_code(raw_part_text, exact_map, compact_map)
        if matched_part is None:
            return VisionResult(
                part_number=None,
                confidence=0.0,
                provider=provider,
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
    else:
        ocr_match = _match_catalog_code(
            observed_part_number, exact_map, compact_map, allow_embedded=True
        )
        if ocr_match and confidence >= 0.75:
            matched_part = ocr_match

    if not matched_part:
        return VisionResult(
            part_number=None,
            confidence=confidence,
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

    label = parsed.get("label")
    return VisionResult(
        part_number=matched_part,
        confidence=confidence,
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
