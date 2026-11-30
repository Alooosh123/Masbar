from __future__ import annotations

from app.deps import get_assistant


def test_identification_without_image_or_question_abstains(client):
    created = client.post(
        "/api/v1/sessions",
        json={"equipment_model": "Caterpillar C15 ACERT"},
    )
    session_id = created.json()["session_id"]

    response = client.post(
        f"/api/v1/sessions/{session_id}/identify",
        json={},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True
    assert body["identified_component"] is None
    assert body["current_step"] is None
    assert body["simulated"] is False
    assert "صورة وسؤال" in body["assistant_message_ar"]

def test_identification_image_without_question_still_identifies(client):
    created = client.post(
        "/api/v1/sessions",
        json={"equipment_model": "Caterpillar C15 ACERT"},
    )
    session_id = created.json()["session_id"]

    response = client.post(
        f"/api/v1/sessions/{session_id}/identify",
        json={"image_base64": "AA=="},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is False
    assert body["identified_component"] is not None
    assert body["current_step"] is None
    assert "تم تحديد" in body["assistant_message_ar"]
