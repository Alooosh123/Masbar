from __future__ import annotations

from app.adapters.chat.cohere_chat import ChatReply
from app.deps import get_chat_service
from app.main import app  # noqa: F401  (imports the FastAPI application)


class FakeChat:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def reply(
        self,
        message: str,
        history: list[dict[str, str]] | None = None,
        context: str | None = None,
        image_base64: str | None = None,
        describe: bool = False,
        manual_context: str | None = None,
    ) -> ChatReply:
        self.calls.append(
            {
                "message": message,
                "history": history or [],
                "context": context,
                "image_base64": image_base64,
                "describe": describe,
                "manual_context": manual_context,
            }
        )
        return ChatReply(text="هذه إجابة عامة تجريبية.", provider="fake")


def _chat(client, message: str = "", **extra) -> dict:
    response = client.post("/api/v1/chat", json={"message": message, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _confirm_part(client, session_id: str) -> dict:
    response = client.post(f"/api/v1/sessions/{session_id}/confirm")
    assert response.status_code == 200, response.text
    return response.json()


def _use_fake_chat(monkeypatch) -> FakeChat:
    fake = FakeChat()
    monkeypatch.setattr(get_chat_service(), "chat", fake)
    return fake


def test_welcome_lists_equipment_and_quick_replies(client):
    body = _chat(client)
    assert body["source"] == "system"
    assert len(body["equipment"]) == 2
    assert any("ابدأ جلسة" in reply for reply in body["quick_replies"])
    assert "الكاميرا" in " ".join(body["quick_replies"])


def test_image_without_question_starts_identification_contract(client):
    body = _chat(client, "", image_base64="AA==", mode="identify")
    assert body["request_id"]
    assert body["status"] == "ok"
    assert body["simulated"] is True
    assert body["part"] is not None
    assert body["part"]["confirmed"] is False
    assert body["question"] == {"text": None, "input_mode": "text"}
    assert body["safety_warnings"] == []
    assert body["answer"] is None
    assert body["sources"] == []
    assert body["validation"]["identity_confirmed"] is False
    assert body["abstention"] is None
    assert body["error"] is None
    assert body["session"]["identified_component"] is not None


def test_chat_response_contract_carries_voice_input_and_simulation_flag(client):
    body = _chat(
        client,
        "ما هذه القطعة في محرك C15؟",
        image_base64="AA==",
        mode="identify",
        input_mode="voice",
    )
    assert body["status"] == "ok"
    assert body["simulated"] is True
    assert body["part"] is not None
    assert body["part"]["confirmed"] is False
    assert body["question"] == {"text": "ما هذه القطعة في محرك C15؟", "input_mode": "voice"}
    assert body["validation"]["identity_confirmed"] is False
    assert body["validation"]["evidence_found"] is False
    assert body["answer"] is None
    assert body["sources"] == []
    assert body["abstention"] is None
    assert body["error"] is None

def test_image_without_question_identifies_and_asks_what_is_needed(client):
    body = _chat(client, "", image_base64="AA==", mode="identify")
    assert body["session"] is not None
    assert body["session"]["identified_component"] is not None
    assert body["session"]["identified_component"]["confirmed"] is False
    assert "ما الذي تريد معرفته" in body["message_ar"]
    assert "أكد" in body["message_ar"]


def test_camera_and_microphone_actions(client):
    assert _chat(client, "افتح الكاميرا")["action"] == "open_camera"
    assert _chat(client, "أغلق الكاميرا")["action"] == "close_camera"
    assert _chat(client, "شغّل الميكروفون")["action"] == "start_listening"
    assert _chat(client, "أوقف الميكروفون")["action"] == "stop_listening"


def test_equipment_catalog_from_chat(client):
    body = _chat(client, "ما المعدات المتاحة؟")
    names = {item["equipment_family"] for item in body["equipment"]}
    assert names == {
        "Caterpillar C15 ACERT",
        "Siemens S7-1200 Control Panel",
    }


def test_start_session_from_arabic_message(client):
    body = _chat(client, "ابدأ جلسة على C15")
    assert body["session"] is not None
    assert body["session"]["equipment_model"] == "Caterpillar C15 ACERT"
    assert body["session"]["state"] == "CREATED"


def test_component_catalog_in_chat(client):
    start = _chat(client, "ابدأ جلسة على C15 طرمبة")
    session_id = start["session"]["session_id"]
    body = _chat(client, "اعرض القطع", session_id=session_id)
    part_numbers = {item["part_number"] for item in body["components"]}
    assert "312-5620" in part_numbers
    assert len(body["components"]) == 3


def test_identify_by_part_number_from_chat(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    body = _chat(client, "حدد القطعة 312-5620", session_id=session_id)
    assert body["session"]["state"] == "IDENTIFIED"
    assert body["session"]["identified_component"]["part_number"] == "312-5620"
    assert body["session"]["identified_component"]["confirmed"] is False
    assert body["session"]["current_step"] is None
    assert body["session"]["procedure_available"] is False
    assert body["session"]["safety_lockout"] is None
    confirmed = _confirm_part(client, session_id)
    assert confirmed["identified_component"]["confirmed"] is True
    assert confirmed["safety_lockout"]["source_status"] == "unverified"
    assert confirmed["safety_lockout"]["checklist"] == []


def test_unverified_torque_and_loto_are_blocked_in_chat(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    identified = _chat(client, "حدد القطعة 312-5620", session_id=session_id)

    assert identified["session"]["procedure_available"] is False
    assert identified["session"]["safety_lockout"] is None
    confirmed = _confirm_part(client, session_id)
    assert confirmed["safety_lockout"]["checklist"] == []

    blocked = _chat(client, "كم العزم؟", session_id=session_id)
    assert blocked["session"]["state"] == "IDENTIFIED"
    assert "NOT FOUND" in blocked["message_ar"]
    assert "45" not in blocked["message_ar"]

    loto = client.post(
        f"/api/v1/sessions/{session_id}/loto",
        json={"confirmed_item_ids": []},
    )
    assert loto.status_code == 409
    assert loto.json()["detail"]["code"] == "safety_not_verified"

    torque = _chat(client, "كم العزم؟", session_id=session_id)
    assert "NOT FOUND" in torque["message_ar"]
    assert "45" not in torque["message_ar"]
    assert torque["session"]["current_step"] is None
    assert torque["session"]["procedure_available"] is False



def test_next_step_from_chat_is_blocked_for_unverified_component(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    _chat(client, "312-5620", session_id=session_id)

    before_confirmation = _chat(client, "الخطوة التالية", session_id=session_id)
    assert before_confirmation["abstained"] is True
    _confirm_part(client, session_id)

    body = _chat(client, "الخطوة التالية", session_id=session_id)
    assert body["session"]["current_step"] is None
    assert body["session"]["procedure_available"] is False
    assert body["abstained"] is True



def test_safety_question_without_session_never_calls_llm(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "كم عزم صمام 312-5620؟")
    assert body["source"] == "system"
    assert "NOT FOUND" in body["message_ar"]
    assert "45" not in body["message_ar"]
    assert body["abstained"] is True
    assert fake.calls == []


def test_voice_loto_confirmation_is_rejected(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    _chat(client, "حدد القطعة 312-5620", session_id=session_id)
    _confirm_part(client, session_id)

    body = _chat(client, "تم العزل", session_id=session_id)
    assert "غير معتمدة" in body["message_ar"]
    assert body["session"]["state"] == "IDENTIFIED"
    assert body["session"]["procedure_available"] is False
    assert body["abstained"] is True


def test_general_chat_uses_configured_provider(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "tell me a joke")
    assert body["source"] == "general"
    assert body["abstained"] is False
    assert body["message_ar"] == "هذه إجابة عامة تجريبية."
    assert len(fake.calls) == 1


def test_manual_search_disabled_abstains_with_authentication_guidance(client):
    body = _chat(client, "ابحث في الكتيبات عن shaft seal")
    assert body["abstained"] is True
    assert "المصادقة والصلاحيات" in body["message_ar"]


def test_image_without_question_does_not_call_general_chat(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "", image_base64="AA==")
    assert body["source"] == "vision"
    assert body["session"] is not None
    assert body["session"]["identified_component"] is not None
    assert fake.calls == []


def test_maintenance_question_without_confirmed_equipment_abstains(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "low hydraulic oil level")
    assert body["abstained"] is True
    assert "مكوّن" in body["abstention_reason_ar"]
    assert body["equipment"] == []
    assert fake.calls == []


def test_maintenance_question_with_session_uses_manual_retrieval(client, monkeypatch):
    from app.deps import get_chat_service
    from app.services.chat import ChatService

    service = get_chat_service()
    service.settings.manual_search_enabled = True
    service.settings.environment = "test"

    fake = _use_fake_chat(monkeypatch)
    start = _chat(client, "ابدأ جلسة على 320D")
    assert start["session"] is None
    assert start["abstained"] is True
    assert "320D غير مدعومة" in start["message_ar"]
    assert "المعدات المتاحة" in start["message_ar"]
    body = _chat(client, "low hydraulic oil level")
    assert body["abstained"] is True
    assert "مكوّن" in body["abstention_reason_ar"]
    assert fake.calls == []


def test_explicit_image_identification_uses_global_catalog_and_new_session(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    start = _chat(client, "ابدأ جلسة على C15")
    old_session_id = start["session"]["session_id"]

    body = _chat(
        client,
        "حدد القطعة 312-5620",
        image_base64="AA==",
        mode="identify",
        session_id=old_session_id,
    )
    assert body["session"]["state"] == "IDENTIFIED"
    assert body["session"]["identified_component"]["part_number"] == "312-5620"
    new_session_id = body["session"]["session_id"]
    assert new_session_id != old_session_id
    _confirm_part(client, new_session_id)
    assert fake.calls == []


def test_chat_unhandled_provider_exception_returns_safe_service_error(client, monkeypatch):
    from app.api.routes import chat as chat_route

    class BrokenChatService:
        async def handle(self, request):
            raise RuntimeError("private provider stack trace")

    monkeypatch.setattr(chat_route, "get_chat_service", lambda: BrokenChatService())
    response = client.post("/api/v1/chat", json={"message": "مرحبا"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "chat_temporarily_unavailable"
    assert "private provider stack trace" not in response.text


def test_conceptual_industrial_question_uses_provider_without_leaking_internal_text(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "اشرح معنى لوحة التحكم بشكل مبسط.")
    assert body["abstained"] is False
    assert body["source"] == "general"
    assert "User asks" not in body["message_ar"]
    assert "We should respond" not in body["message_ar"]
    assert len(fake.calls) == 1


def test_unverified_part_number_is_not_presented_as_oem_citation(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    _chat(client, "حدد القطعة 312-5620", session_id=session_id)
    _confirm_part(client, session_id)
    body = _chat(client, "ما رقم القطعة؟", session_id=session_id)
    assert body["abstained"] is True
    assert "SENR9834-08" not in body["message_ar"]
    assert "PRELIMINARY" in body["message_ar"]
    assert "Solenoid / Pump Solenoid Valve" in body["message_ar"]


def test_general_questions_are_answered_by_configured_chat_provider(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "اشرح لي باختصار ما وظيفة المضخة؟")
    assert body["message_ar"] == "هذه إجابة عامة تجريبية."
    assert body["source"] == "general"
    assert not body["abstained"]
    assert len(fake.calls) == 1
    assert fake.calls[0]["message"] == "اشرح لي باختصار ما وظيفة المضخة؟"


def test_legacy_describe_mode_is_identification_only(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(
        client,
        "صف ما يظهر في الصورة",
        image_base64="AA==",
        mode="describe",
    )
    assert body["source"] == "vision"
    assert body["session"] is not None
    assert body["session"]["identified_component"] is not None
    assert "ما الذي تريد معرفته" in body["message_ar"]
    assert fake.calls == []

def test_general_chat_reports_missing_provider_configuration(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", None)
    body = _chat(client, "اشرح ما هو نظام PLC")
    assert body["abstained"] is True
    assert "COHERE_API_KEY" in body["message_ar"]
    assert "مزود المحادثة غير مهيأ" in body["abstention_reason_ar"]


def test_image_identification_does_not_depend_on_general_chat_provider(client, monkeypatch):
    service = get_chat_service()
    monkeypatch.setattr(service, "chat", None)
    body = _chat(
        client,
        "صف هذه الصورة",
        image_base64="AA==",
        mode="describe",
    )
    assert body["session"] is not None
    assert body["session"]["identified_component"] is not None
    assert not body["abstained"]


def test_3125620_function_question_uses_preliminary_knowledge_after_confirmation(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    identified = _chat(client, "حدد القطعة 312-5620")
    session_id = identified["session"]["session_id"]
    _confirm_part(client, session_id)
    body = _chat(client, "What is the function of this component?", session_id=session_id)
    assert body["source"] == "system"
    assert "حالة الدليل: PRELIMINARY" in body["message_ar"]
    assert "IVA" in body["message_ar"]
    assert fake.calls == []


def test_3125620_symptom_question_returns_not_found_without_inventing_failures(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    identified = _chat(client, "حدد القطعة 312-5620")
    session_id = identified["session"]["session_id"]
    _confirm_part(client, session_id)
    body = _chat(client, "What symptoms could indicate a problem with this component?", session_id=session_id)
    assert body["source"] == "system"
    assert "NOT FOUND" in body["message_ar"]
    assert "Diagnostics / resistance values" in body["message_ar"]
    assert fake.calls == []


def test_3125620_initial_inspection_returns_preliminary_noninvasive_checks(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    identified = _chat(client, "حدد القطعة 312-5620")
    session_id = identified["session"]["session_id"]
    _confirm_part(client, session_id)
    body = _chat(client, "How can I perform an initial inspection of this component?", session_id=session_id)
    assert body["source"] == "system"
    assert "PRELIMINARY" in body["message_ar"]
    assert "دون فك" in body["message_ar"]
    assert "رقم ترتيب المحرك" in body["message_ar"]
    assert fake.calls == []


def test_3125620_removal_and_replacement_return_not_found(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    identified = _chat(client, "حدد القطعة 312-5620")
    session_id = identified["session"]["session_id"]
    _confirm_part(client, session_id)
    body = _chat(client, "How do I remove and replace this component?", session_id=session_id)
    assert body["abstained"] is True
    assert "NOT FOUND" in body["message_ar"]
    assert "لا تبدأ الصيانة" in body["message_ar"]
    assert fake.calls == []


def test_3125620_torque_specification_is_not_fabricated(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)
    body = _chat(client, "What torque specification should I use for 312-5620?")
    assert body["abstained"] is True
    assert "NOT FOUND" in body["message_ar"]
    assert "Torque values" in body["message_ar"]
    assert "45" not in body["message_ar"]
    assert fake.calls == []
