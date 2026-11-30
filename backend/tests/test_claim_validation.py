from pathlib import Path

from app.knowledge.claim_validation import format_claim_answer, load_claims


def test_claims_record_loads_and_preserves_unresolved_status():
    data = load_claims()
    assert data is not None
    assert data["overall_status"] == "CONFLICT_UNRESOLVED"
    assert all(claim["status"] != "VERIFIED" for claim in data["claims"])


def test_identity_question_surfaces_all_conflicting_candidates():
    data = load_claims()
    assert data is not None
    answer = format_claim_answer(data, "ما هو اسم القطعة 312-5620؟")
    assert "Fuel Injection Actuator Control Valve" in answer
    assert "Solenoid / Pump Solenoid Valve" in answer
    assert "C9 Common Rail Injector" in answer
    assert "غير متحقق" in answer


def test_application_query_keeps_c15_not_found_and_preliminary_applications():
    data = load_claims()
    assert data is not None
    answer = format_claim_answer(data, "هل يناسب C15 ACERT أو C6.4؟")
    assert "C15 ACERT compatibility" in answer or "C15 ACERT" in answer
    assert "C6.4" in answer
    assert "أولي" in answer
    assert "غير موجود في المصادر المتاحة" in answer


def test_technical_query_returns_missing_values_without_inventing_specs():
    data = load_claims()
    assert data is not None
    answer = format_claim_answer(data, "ما مقاومة الملف وعزم الشد وطريقة الإصلاح؟")
    assert "Physical specifications" in answer
    assert "Diagnostics / resistance values" in answer
    assert "Torque values" in answer
    assert "غير موجود في المصادر المتاحة" in answer
    assert "45 Nm" not in answer


def test_invalid_or_missing_claim_file_fails_closed(tmp_path):
    assert load_claims(tmp_path / "missing.json") is None
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{bad json", encoding="utf-8")
    assert load_claims(malformed) is None
    wrong_part = tmp_path / "wrong-part.json"
    wrong_part.write_text('{"part_number":"999"}', encoding="utf-8")
    assert load_claims(wrong_part) is None
