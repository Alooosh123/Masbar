from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.adapters.vision.base import build_vision_result_from_parsed
from app.core.config import get_settings
from app.deps import get_chat_service, get_kb, get_manual_library, reset_caches
from app.knowledge.manual_index import (
    ManualChunk,
    ManualDocument,
    ManualIndex,
    ManualLibrary,
    write_manual_index,
)
from app.main import app


def test_vlm_parser_normalizes_spacing_and_promotes_exact_ocr_match():
    kb = get_kb()
    candidates = kb.components_for("Caterpillar C15 ACERT")

    # Hyphen/space variance in part_number resolves cleanly to canonical ID.
    spaced = build_vision_result_from_parsed(
        {
            "part_number": "312 5620",
            "confidence": 0.91,
            "observed_part_number": "312 5620",
            "manufacturer": "Caterpillar",
        },
        candidates,
        "openai-compatible:test",
    )
    assert spaced.error is None
    assert spaced.part_number == "312-5620"

    # When VLM leaves part_number blank but reads exact code in OCR with high confidence.
    promoted = build_vision_result_from_parsed(
        {
            "part_number": "",
            "confidence": 0.88,
            "observed_part_number": "CAT 3125620",
            "visible_markings": ["CAT FUEL ACTUATOR", "312-5620"],
        },
        candidates,
        "openai-compatible:test",
    )
    assert promoted.error is None
    assert promoted.part_number == "312-5620"

    # Out-of-catalog codes must remain strictly rejected.
    rejected = build_vision_result_from_parsed(
        {
            "part_number": "999-8888",
            "confidence": 0.95,
            "observed_part_number": "999-8888",
        },
        candidates,
        "openai-compatible:test",
    )
    assert rejected.part_number is None
    assert rejected.error == "part_number_not_in_candidates"
    assert rejected.confidence == 0.0


def test_bilingual_rag_expands_wiring_fault_and_preserves_full_excerpts(tmp_path):
    doc = ManualDocument(
        doc_id="siemens-s7-test",
        title="S7-1200 Programmable controller — System Manual V4.7",
        manufacturer="Siemens AG",
        equipment_models=["Siemens S7-1200 Control Panel"],
        model_codes=["SIMATIC S7-1200"],
        document_number="A5E02486680-AQ",
        revision="V4.7",
        language="en",
        sha256="c" * 64,
        page_count=100,
        text_pages=2,
        pages_requiring_ocr=0,
        indexed_at=datetime.now(timezone.utc),
        rights_confirmed=True,
        rights_note="Authorized test fixture for bilingual RAG",
    )
    long_wiring_text = (
        "Wiring and power supply connections for CPU 1214C DC/DC/DC. "
        + "Connect 24 VDC supply to L+ and M terminals carefully following polarity markings. " * 12
        + "VERIFY_END_MARKER_PRESERVED"
    )
    chunk = ManualChunk(
        chunk_id="c" * 64,
        doc_id="siemens-s7-test",
        pdf_page_index=15,
        pdf_page_number=16,
        printed_page_number=16,
        chunk_index=0,
        section_title="Wiring and Power Supply Diagnostics",
        text=long_wiring_text,
    )
    write_manual_index(ManualIndex(document=doc, chunks=[chunk]), tmp_path)
    library = ManualLibrary.load(tmp_path)

    hits = library.search(
        "توصيل أسلاك الجهد الكهربائي",
        equipment_model="Siemens S7-1200 Control Panel",
    )
    assert hits
    assert len(hits[0].excerpt) > 520
    assert "Wiring and power supply connections" in hits[0].excerpt

    diag_hits = library.search(
        "تشخيص أعطال التغذية",
        equipment_model="Siemens S7-1200 Control Panel",
    )
    assert diag_hits
    assert diag_hits[0].pdf_page_number == 16


def test_unverified_manual_procedure_surfaces_engineering_review_hints(tmp_path, monkeypatch):
    doc = ManualDocument(
        doc_id="grundfos-test",
        title="Service instructions CR 1, CR 3 and CR 5",
        manufacturer="Grundfos",
        equipment_models=["Caterpillar C15 ACERT"],
        model_codes=["CR 5"],
        document_number="96546866",
        revision="2007-04",
        language="en",
        sha256="d" * 64,
        page_count=20,
        text_pages=1,
        pages_requiring_ocr=0,
        indexed_at=datetime.now(timezone.utc),
        rights_confirmed=True,
        rights_note="Authorized synthetic test fixture",
        verification_status="UNVERIFIED",
    )
    chunk = ManualChunk(
        chunk_id="d" * 64,
        doc_id="grundfos-test",
        pdf_page_index=4,
        pdf_page_number=5,
        printed_page_number=5,
        chunk_index=0,
        section_title="312-5620 Valve Removal Reference",
        text="312-5620 Fuel Injection Actuator Control Valve preliminary inspection and removal notes.",
    )
    write_manual_index(ManualIndex(document=doc, chunks=[chunk]), tmp_path)

    monkeypatch.setenv("MANUAL_INDEX_DIR", str(tmp_path))
    monkeypatch.setenv("MANUAL_SEARCH_ENABLED", "true")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("ENVIRONMENT", "development")
    get_settings.cache_clear()
    reset_caches()

    try:
        with TestClient(app) as client:
            start = client.post("/api/v1/chat", json={"message": "ابدأ جلسة على C15"}).json()
            sid = start["session"]["session_id"]
            client.post("/api/v1/chat", json={"message": "حدد القطعة 312-5620", "session_id": sid})
            client.post(f"/api/v1/sessions/{sid}/confirm")

            res = client.post(
                "/api/v1/chat",
                json={"message": "ابحث في الدليل عن طريقة فك القطعة 312-5620", "session_id": sid},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["abstained"] is True
            assert "NOT FOUND" in body["message_ar"]
            assert "UNVERIFIED" in body["message_ar"]
            assert "nameplate_reference" in body["message_ar"]
    finally:
        reset_caches()
        get_settings.cache_clear()


def test_unclear_image_returns_photography_guidance_and_quick_replies(client, monkeypatch):
    from app.adapters.vision.base import VisionResult

    service = get_chat_service()

    async def blurry(*args, **kwargs):
        return None, VisionResult(
            part_number=None,
            confidence=0.25,
            provider="openai-compatible:test",
            error="no_match",
            visible_markings=("CAT",),
        )

    monkeypatch.setattr(service.assistant, "identify_from_image", blurry)
    res = client.post(
        "/api/v1/chat",
        json={"message": "حدد القطعة", "image_base64": "AA==", "mode": "identify"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["abstained"] is True
    assert "لوحة البيانات" in body["message_ar"]
    assert "أرسل رقم القطعة" in body["quick_replies"]


def test_demo_catalog_component_returns_clear_answers_instead_of_blank_not_found(monkeypatch):
    monkeypatch.setenv("MANUAL_SEARCH_ENABLED", "true")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("ENVIRONMENT", "development")
    get_settings.cache_clear()
    reset_caches()

    try:
        with TestClient(app) as client:
            start = client.post("/api/v1/chat", json={"message": "ابدأ جلسة على C15"}).json()
            sid = start["session"]["session_id"]
            client.post("/api/v1/chat", json={"message": "حدد القطعة DEMO-C15-FFB-01", "session_id": sid})
            confirm = client.post(f"/api/v1/sessions/{sid}/confirm").json()
            assert confirm["safety_lockout"]["severity"] == "WARNING"

            fn_res = client.post("/api/v1/chat", json={"message": "ما وظيفة هذا المكوّن؟", "session_id": sid}).json()
            assert fn_res["abstained"] is False
            assert "قاعدة فلتر الوقود" in fn_res["message_ar"]

            diag_res = client.post("/api/v1/chat", json={"message": "كيف أشخص عطلًا؟", "session_id": sid}).json()
            assert diag_res["abstained"] is False
            assert "تسريب ديزل" in diag_res["message_ar"]
            assert "DEMO-C15-FFG-01" in diag_res["message_ar"]

            fix_res = client.post("/api/v1/chat", json={"message": "كيف أصلحه؟", "session_id": sid}).json()
            assert fix_res["abstained"] is False
            assert "خرطوم دخول الوقود" in fix_res["message_ar"]

            torque_res = client.post("/api/v1/chat", json={"message": "كم عزم الشد؟", "session_id": sid}).json()
            assert torque_res["abstained"] is True
            assert "NOT FOUND" in torque_res["message_ar"]
            assert "25" not in torque_res["message_ar"]
            assert "قيمة إرشادية عامة" in torque_res["message_ar"]
            assert "تحذير سلامة عام" in torque_res["message_ar"]

            # General electrical reference + safety warning without active session
            gen_res = client.post("/api/v1/chat", json={"message": "كم عزم الشد؟"}).json()
            assert "قيمة إرشادية عامة" in gen_res["message_ar"]
            assert "تحذير سلامة عام" in gen_res["message_ar"]
    finally:
        reset_caches()
        get_settings.cache_clear()
