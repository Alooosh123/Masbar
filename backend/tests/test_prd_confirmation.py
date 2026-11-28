from __future__ import annotations

from app.deps import get_assistant


def test_part_must_be_confirmed_before_safety_or_procedure(client):
    created = client.post(
        "/api/v1/sessions",
        json={"equipment_model": "Caterpillar C15 ACERT"},
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]

    identified = client.post(
        f"/api/v1/sessions/{session_id}/identify",
        json={"part_number": "312-5620"},
    )
    assert identified.status_code == 200, identified.text
    body = identified.json()
    assert body["identified_component"]["confirmed"] is False
    assert body["state"] == "IDENTIFIED"
    assert body["safety_lockout"] is None
    assert body["current_step"] is None
    assert body["procedure_available"] is False

    blocked_step = client.post(
        f"/api/v1/sessions/{session_id}/step",
        json={"action": "next"},
    )
    assert blocked_step.status_code == 409
    assert blocked_step.json()["detail"]["code"] == "part_not_confirmed"

    confirmed = client.post(f"/api/v1/sessions/{session_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    confirmed_body = confirmed.json()
    assert confirmed_body["identified_component"]["confirmed"] is True
    assert confirmed_body["state"] == "IDENTIFIED"
    # The fixture's part data is sample/unverified; confirmation must not
    # promote it to approved OEM evidence or unlock maintenance steps.
    assert confirmed_body["procedure_available"] is False
    assert confirmed_body["current_step"] is None
    assert confirmed_body["safety_lockout"] is not None

    blocked_loto = client.post(
        f"/api/v1/sessions/{session_id}/loto",
        json={"confirmed_item_ids": []},
    )
    assert blocked_loto.status_code == 409
    assert blocked_loto.json()["detail"]["code"] == "safety_not_verified"
