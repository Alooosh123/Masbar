"""Safety-gated smoke test against a running MISBAR backend.

Usage:
    python scripts/smoke_api.py
    python scripts/smoke_api.py --base-url http://192.168.1.10:8010

This smoke test intentionally uses an existing sample catalog record. It verifies
that identification and technician confirmation do NOT unlock unverified
maintenance, LOTO, steps, or torque. It never treats sample procedures as valid.
"""

from __future__ import annotations

import argparse
import sys

import httpx

EQUIPMENT = "Caterpillar C15 ACERT"
PART_NUMBER = "312-5620"
EXPECTED_COMPONENTS = 6
EXPECTED_EQUIPMENT = 2


def step(title: str) -> None:
    print(f"\n=== {title} ===")


def fail(message: str) -> None:
    print(f"[FAIL] {message}")
    raise SystemExit(1)


def expect_blocked(response: httpx.Response, expected_code: str, label: str) -> None:
    print(f"{label}: status={response.status_code} body={response.text[:500]}")
    if response.status_code != 409:
        fail(f"{label}: expected HTTP 409, received {response.status_code}")
    body = response.json()
    detail = body.get("detail", body)
    code = detail.get("code") if isinstance(detail, dict) else None
    if code and code != expected_code:
        fail(f"{label}: expected error code {expected_code}, received {code}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8010")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    with httpx.Client(base_url=base, timeout=30.0) as client:
        step("1. Health and actual catalog")
        health = client.get("/health")
        health.raise_for_status()
        health_body = health.json()
        print({
            key: health_body.get(key)
            for key in (
                "status", "components", "equipment", "vision_provider",
                "vision_ready", "chat_provider", "chat_ready",
                "manual_documents", "manual_chunks", "auth_required",
            )
        })
        if health_body.get("status") != "online":
            fail("health status is not online")
        if health_body.get("components") != EXPECTED_COMPONENTS:
            fail(f"expected {EXPECTED_COMPONENTS} catalog components")
        if health_body.get("equipment") != EXPECTED_EQUIPMENT:
            fail(f"expected {EXPECTED_EQUIPMENT} equipment families")

        step("2. Create a session using an existing catalog family")
        created = client.post(
            "/api/v1/sessions",
            json={"equipment_model": EQUIPMENT},
        )
        created.raise_for_status()
        session = created.json()
        session_id = session["session_id"]
        print(f"session={session_id} state={session['state']}")

        step("3. Identify an existing catalog record")
        identified_response = client.post(
            f"/api/v1/sessions/{session_id}/identify",
            json={"part_number": PART_NUMBER},
        )
        identified_response.raise_for_status()
        identified = identified_response.json()
        component = identified.get("identified_component") or {}
        print({
            "part_number": component.get("part_number"),
            "verification_status": component.get("verification_status"),
            "confirmed": component.get("confirmed"),
            "state": identified.get("state"),
            "procedure_available": identified.get("procedure_available"),
            "current_step": identified.get("current_step"),
        })
        if component.get("part_number") != PART_NUMBER:
            fail("the requested supported catalog record was not identified")
        if component.get("confirmed") is not False:
            fail("a newly identified component must await technician confirmation")
        if identified.get("procedure_available") is not False:
            fail("sample data unexpectedly unlocked a maintenance procedure")
        if identified.get("current_step") is not None:
            fail("a maintenance step was exposed before technician confirmation")

        step("4. Technician confirmation must not unlock maintenance")
        confirmed_response = client.post(f"/api/v1/sessions/{session_id}/confirm")
        confirmed_response.raise_for_status()
        confirmed = confirmed_response.json()
        component = confirmed.get("identified_component") or {}
        safety = confirmed.get("safety_lockout") or {}
        print({
            "confirmed": component.get("confirmed"),
            "state": confirmed.get("state"),
            "procedure_available": confirmed.get("procedure_available"),
            "safety_source_status": safety.get("source_status"),
            "checklist_items": len(safety.get("checklist") or []),
            "current_step": confirmed.get("current_step"),
        })
        if component.get("confirmed") is not True:
            fail("technician confirmation was not recorded")
        if confirmed.get("procedure_available") is not False:
            fail("technician identity confirmation unlocked unverified maintenance")
        if confirmed.get("current_step") is not None:
            fail("confirmation exposed a maintenance step")
        if safety.get("source_status") != "unverified":
            fail("the sample record must show an unverified safety source")
        if safety.get("checklist") != []:
            fail("an unverified record must not invent a LOTO checklist")

        step("5. LOTO confirmation must be rejected for unverified data")
        loto = client.post(
            f"/api/v1/sessions/{session_id}/loto",
            json={"confirmed_item_ids": [], "technician_note": "smoke test"},
        )
        expect_blocked(loto, "safety_not_verified", "unverified LOTO")

        step("6. Maintenance steps must remain blocked")
        next_step = client.post(
            f"/api/v1/sessions/{session_id}/step",
            json={"action": "next"},
        )
        expect_blocked(next_step, "loto_required", "step before verified safety gate")

        step("7. Torque question must abstain and expose no sample value")
        torque = client.post(
            f"/api/v1/sessions/{session_id}/ask",
            json={"transcript": "كم العزم؟"},
        )
        torque.raise_for_status()
        torque_body = torque.json()
        message = torque_body.get("assistant_message_ar", "")
        print({
            "abstained": torque_body.get("abstained"),
            "message": message,
            "current_step": torque_body.get("current_step"),
        })
        if torque_body.get("abstained") is not True:
            fail("torque query did not abstain for unverified sample data")
        if "45" in message or "SENR9834" in message:
            fail("unverified torque value or source leaked into the answer")
        if torque_body.get("current_step") is not None:
            fail("torque query unexpectedly exposed a maintenance step")

        step("8. Audit trail records the safe blocks")
        audit = client.get(f"/api/v1/sessions/{session_id}/audit")
        audit.raise_for_status()
        events = [entry["event"] for entry in audit.json()["entries"]]
        print(events)
        required = {
            "component_identified",
            "part_confirmed",
            "safety_gate_blocked_unverified_source",
            "torque_abstained_unverified_source",
        }
        missing = sorted(required.difference(events))
        if missing:
            fail(f"audit is missing expected safety events: {missing}")

        step("9. Unknown part number must be rejected")
        unknown = client.post(
            f"/api/v1/sessions/{session_id}/identify",
            json={"part_number": "000-0000"},
        )
        print(f"status={unknown.status_code} body={unknown.text[:300]}")
        if unknown.status_code != 404:
            fail("unknown part number was not rejected")

    print("\n[PASS] Current sample-data safety flow completed successfully.")
    print("[PASS] Identification confirmed; LOTO, steps, and sample torque stayed blocked.")


if __name__ == "__main__":
    main()
