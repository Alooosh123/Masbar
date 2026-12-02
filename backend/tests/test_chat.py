from __future__ import annotations

from app.adapters.chat.cohere_chat import ChatReply
from app.deps import get_chat_service
from app.adapters.vision.base import VisionResult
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
    assert confirmed["state"] == "IDENTIFIED"
    assert confirmed["current_step"] is None
    assert confirmed["safety_lockout"]["source_status"] == "unverified"
    assert "ما الذي تريد معرفته" in confirmed["assistant_message_ar"]


def test_unverified_torque_and_loto_are_blocked_in_chat(client):
    start = _chat(client, "ابدأ جلسة على C15")
    session_id = start["session"]["session_id"]
    identified = _chat(client, "حدد القطعة 312-5620", session_id=session_id)

    assert identified["session"]["procedure_available"] is False
    assert identified["session"]["safety_lockout"] is None
    confirmed = _confirm_part(client, session_id)
    assert confirmed["state"] == "IDENTIFIED"
    assert confirmed["current_step"] is None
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
    monkeypatch.setattr(service.settings, "manual_search_enabled", True)
    monkeypatch.setattr(service.settings, "environment", "test")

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
    assert body["status"] == "error"
    assert body["error"]["code"] == "chat_provider_not_configured"
    assert body["error"]["retryable"] is False
    assert body["abstained"] is False
    assert body["abstention"] is None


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


def _identified_3125620_session(client) -> str:
    identified = _chat(client, "", image_base64="AA==", mode="identify")
    assert identified["session"]["identified_component"]["part_number"] == "312-5620"
    session_id = identified["session"]["session_id"]
    _confirm_part(client, session_id)
    return session_id


def test_flow_b_image_then_repair_question_returns_only_documented_status(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "How do I repair this component?", session_id=session_id)
    assert body["abstained"] is True
    assert "NOT FOUND" in body["message_ar"]
    assert "Repair, removal, installation, maintenance procedures" in body["message_ar"]
    assert "لا تبدأ الصيانة" in body["message_ar"]
    assert "خطوة 1" not in body["message_ar"]


def test_flow_c_diagnostic_question_does_not_invent_tests(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "How can I diagnose a problem with this component?", session_id=session_id)
    assert body["abstained"] is True
    assert "NOT FOUND" in body["message_ar"]
    assert "Diagnostics / resistance values" in body["message_ar"]
    assert "اختبر المقاومة" not in body["message_ar"]


def test_flow_d_electrical_question_returns_missing_values_only(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "What is its operating voltage and resistance?", session_id=session_id)
    assert body["abstained"] is True
    assert "Physical specifications" in body["message_ar"]
    assert "Diagnostics / resistance values" in body["message_ar"]
    assert "NOT FOUND" in body["message_ar"]
    assert "24 V" not in body["message_ar"]


def test_flow_e_compatibility_preserves_preliminary_and_missing_statuses(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "Which engines is this component compatible with?", session_id=session_id)
    assert body["abstained"] is True
    assert "C6.4" in body["message_ar"]
    assert "C6.6" in body["message_ar"]
    assert "PRELIMINARY" in body["message_ar"]
    assert "C15 ACERT" in body["message_ar"]
    assert "NOT FOUND" in body["message_ar"]
    assert "VERIFIED — موثّق" not in body["message_ar"]


def test_flow_f_post_installation_follow_up_keeps_active_component(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "What should I check after installing it?", session_id=session_id)
    assert body["abstained"] is True
    assert "312-5620" in body["message_ar"]
    assert "NOT FOUND" in body["message_ar"]
    assert "Repair, removal, installation, maintenance procedures" in body["message_ar"]


def test_flow_g_new_image_replaces_previous_component_context(client, monkeypatch):
    from app.adapters.vision.base import VisionResult
    from app.deps import get_chat_service

    service = get_chat_service()
    results = iter([
        VisionResult(part_number="312-5620", confidence=0.96, provider="openrouter"),
        VisionResult(part_number="DEMO-S7-CTC-01", confidence=0.97, provider="openrouter"),
    ])

    async def identify_next(image_base64, equipment_model=None, hint=None):
        return next(results)

    monkeypatch.setattr(service.assistant, "_run_vision", identify_next)
    first = _chat(client, "", image_base64="AA==")
    first_session_id = first["session"]["session_id"]
    _confirm_part(client, first_session_id)

    second = _chat(client, "", image_base64="BB==", session_id=first_session_id)
    second_session_id = second["session"]["session_id"]
    assert second_session_id != first_session_id
    assert second["session"]["identified_component"]["part_number"] == "DEMO-S7-CTC-01"
    assert second["session"]["equipment_model"] == "Siemens S7-1200 Control Panel"

    follow_up = _chat(
        client,
        "What is its operating voltage and resistance?",
        session_id=second_session_id,
    )
    assert "312-5620" not in follow_up["message_ar"]
    assert follow_up["session"]["identified_component"]["part_number"] == "DEMO-S7-CTC-01"


def test_flow_h_missing_verified_procedure_never_uses_similar_component(client):
    session_id = _identified_3125620_session(client)
    body = _chat(client, "How do I remove this component?", session_id=session_id)
    assert body["abstained"] is True
    assert "NOT FOUND" in body["message_ar"]
    assert "مكوّن مشابه" not in body["message_ar"] or "لن أستخدم" in body["message_ar"]


def test_question_scoped_manual_rag_filters_by_component_and_preserves_status(client, monkeypatch):
    from app.adapters.chat.cohere_chat import ChatReply
    from app.deps import get_chat_service, get_manual_library
    from app.knowledge.manual_index import ManualSearchHit

    class FakeLibrary:
        documents = [object()]

        def __init__(self):
            self.search_args = None

        def search(self, query, equipment_model=None, limit=5, component_terms=None):
            self.search_args = {
                "query": query,
                "equipment_model": equipment_model,
                "limit": limit,
                "component_terms": component_terms,
            }
            return [ManualSearchHit(
                document_id="siemens-s7",
                title="S7-1200 Programmable controller",
                manufacturer="Siemens",
                document_number="A5E02486680",
                revision="V4.7",
                pdf_page_index=10,
                pdf_page_number=11,
                printed_page_number=11,
                section_title="Electrical characteristics",
                excerpt="The selected module's operating values are described in this section.",
                source_url="https://support.industry.siemens.com/",
                score=0.91,
                record_id="chunk-test-001",
                source_type="oem_manual",
                verification_status="UNVERIFIED",
                verification_notes="No independent content review recorded.",
            )]

    class EvidenceChat:
        def __init__(self):
            self.calls = []

        async def reply(self, message, history=None, context=None, image_base64=None, describe=False, manual_context=None):
            self.calls.append({"message": message, "history": history, "context": context, "manual_context": manual_context})
            return ChatReply(text="لم يثبت المقتطف قيمة محددة للجهد أو المقاومة [S1].", provider="fake")

    service = get_chat_service()
    monkeypatch.setattr(service.settings, "manual_search_enabled", True)
    monkeypatch.setattr(service.settings, "environment", "test")
    library = FakeLibrary()
    evidence_chat = EvidenceChat()
    fake_loader = lambda: library
    fake_loader.cache_clear = get_manual_library.cache_clear
    monkeypatch.setattr("app.deps.get_manual_library", fake_loader)
    monkeypatch.setattr(service, "chat", evidence_chat)

    start = _chat(client, "ابدأ جلسة على Siemens S7-1200")
    session_id = start["session"]["session_id"]
    _chat(client, "حدد القطعة DEMO-S7-CTC-01", session_id=session_id)
    _confirm_part(client, session_id)

    body = _chat(client, "What is the operating voltage of this component?", session_id=session_id)
    assert body["abstained"] is True
    assert "UNVERIFIED" in body["message_ar"]
    assert "chunk-test-001" in body["message_ar"]
    assert library.search_args["equipment_model"] == "Siemens S7-1200 Control Panel"
    assert "DEMO-S7-CTC-01" in library.search_args["component_terms"]
    assert evidence_chat.calls[0]["history"] == []
    assert "UNVERIFIED" in evidence_chat.calls[0]["manual_context"]


def test_image_without_exact_match_returns_preliminary_catalog_candidates(client, monkeypatch):
    from app.adapters.vision.base import VisionResult

    service = get_chat_service()

    async def candidate_only(*args, **kwargs):
        return None, VisionResult(
            part_number=None,
            confidence=0.61,
            provider="cohere:test-model",
            error="no_match",
            observed_part_number="312-56?0",
            manufacturer="Caterpillar",
            visible_markings=("Caterpillar", "312-56?0"),
            candidate_part_numbers=("312-5620",),
        )

    monkeypatch.setattr(service.assistant, "identify_from_image", candidate_only)
    body = _chat(client, "", image_base64="AA==", mode="identify")

    assert body["source"] == "vision"
    assert body["abstained"] is False
    assert body["session"] is None
    assert [item["part_number"] for item in body["components"]] == ["312-5620"]
    assert "ترشيحات أولية" in body["message_ar"]
    assert "تحديدًا مؤكدًا" in body["message_ar"]


def test_verified_manual_repair_can_be_retrieved_when_catalog_record_is_preliminary(client, monkeypatch):
    from app.adapters.chat.cohere_chat import ChatReply
    from app.deps import get_chat_service, get_manual_library
    from app.knowledge.manual_index import ManualSearchHit

    class VerifiedLibrary:
        documents = [object()]

        def search(self, query, equipment_model=None, limit=5, component_terms=None):
            assert "312-5620" in component_terms
            return [ManualSearchHit(
                document_id="caterpillar-service",
                title="Caterpillar Engine Service Manual",
                manufacturer="Caterpillar",
                document_number="OEM-SERVICE",
                revision="current",
                pdf_page_index=20,
                pdf_page_number=21,
                printed_page_number=21,
                section_title="Component repair",
                excerpt="The manual documents the component-specific repair procedure.",
                source_url="https://www.cat.com/",
                score=0.96,
                record_id="verified-repair-001",
                source_type="oem_manual",
                verification_status="VERIFIED",
                verification_notes="Reviewed against the matching OEM manual.",
            )]

    class EvidenceChat:
        def __init__(self):
            self.calls = []

        async def reply(self, message, history=None, context=None, image_base64=None, describe=False, manual_context=None):
            self.calls.append({"message": message, "manual_context": manual_context})
            return ChatReply(
                text="يوثق دليل الشركة إجراء الإصلاح الخاص بالمكوّن [S1].",
                provider="fake",
            )

    service = get_chat_service()
    monkeypatch.setattr(service.settings, "manual_search_enabled", True)
    monkeypatch.setattr(service.settings, "environment", "test")
    library = VerifiedLibrary()
    fake_loader = lambda: library
    fake_loader.cache_clear = get_manual_library.cache_clear
    monkeypatch.setattr("app.deps.get_manual_library", fake_loader)
    evidence_chat = EvidenceChat()
    monkeypatch.setattr(service, "chat", evidence_chat)

    session_id = _identified_3125620_session(client)
    body = _chat(client, "How do I repair this component?", session_id=session_id)

    assert body["source"] == "general"
    assert body["abstained"] is False
    assert "الإصلاح الخاص بالمكوّن" in body["message_ar"]
    assert "VERIFIED" in body["message_ar"]
    assert evidence_chat.calls
    assert "VERIFIED" in evidence_chat.calls[0]["manual_context"]


def test_unknown_industrial_component_gets_open_world_visual_description(client, monkeypatch):
    service = get_chat_service()

    async def identify_unknown(*args, **kwargs):
        return None, VisionResult(
            part_number=None,
            confidence=0.87,
            provider="fake-vision:test",
            error="no_match",
            observed_part_number="",
            manufacturer="",
            visual_name="hydraulic pressure relief valve",
            visual_name_ar="صمام تنفيس ضغط هيدروليكي",
            component_category="صمام هيدروليكي",
            likely_function="تنظيم الضغط وتنفيس الزيادة إلى خط الرجوع",
            visual_description="جسم معدني بصمام لولبي ومنفذَي توصيل ظاهرين.",
            visible_features=("جسم معدني", "منفذان", "ضبط لولبي"),
            is_component=True,
        )

    monkeypatch.setattr(service.assistant, "identify_from_image", identify_unknown)
    body = _chat(client, "", image_base64="AA==", mode="identify")

    assert body["status"] == "ok"
    assert body["part"]["name"] == "صمام تنفيس ضغط هيدروليكي"
    assert body["part"]["confirmed"] is False
    assert body["session"] is None
    assert "لم أعثر على سجل مطابق" in body["message_ar"]
    assert "لن أعرض تعليمات صيانة" in body["message_ar"]



def test_general_chat_rejects_internal_model_output_instead_of_showing_it(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)

    async def malformed_reply(**kwargs):
        return ChatReply(
            text="Analysis: We should respond with hidden reasoning. <|im_start|>assistant",
            provider="fake",
        )

    monkeypatch.setattr(fake, "reply", malformed_reply)
    body = _chat(client, "اشرح لي معنى نظام التحكم بشكل مبسط.")

    assert body["status"] == "error"
    assert body["error"]["code"] == "chat_provider_invalid_response"
    assert body["message_ar"].startswith("وصل رد من المساعد بصيغة غير مناسبة")
    assert "Analysis:" not in body["message_ar"]
    assert "im_start" not in body["message_ar"]


def test_general_chat_returns_clean_arabic_output_after_sanitizing(client, monkeypatch):
    fake = _use_fake_chat(monkeypatch)

    async def clean_reply(**kwargs):
        return ChatReply(text="  مرحبًا!\n\nأنا مساعدك في الإجابة عن الأسئلة العامة.  ", provider="fake")

    monkeypatch.setattr(fake, "reply", clean_reply)
    body = _chat(client, "مرحبًا")

    assert body["status"] == "ok"
    assert body["message_ar"] == "مرحبًا!\n\nأنا مساعدك في الإجابة عن الأسئلة العامة."
