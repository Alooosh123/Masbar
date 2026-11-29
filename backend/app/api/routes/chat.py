import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from uuid import uuid4

from app.deps import get_chat_service, get_conversation_store
from app.domain.api_models import (
    ChatRequest, ChatResponse, ChatTurn, MvpPartContract, MvpQuestionContract,
    MvpSafetyWarningContract, MvpSourceContract, MvpAnswerContract, MvpAnswerStepContract,
    MvpValidationContract, MvpAbstentionContract,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request) -> ChatResponse:
    """Handle chat and persist text history without exposing internal exceptions."""
    try:
        response = await _handle_chat(req, request)
        return _attach_mvp_contract(response, req)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled chat request failure")
        request_id = str(uuid4())
        error_code = "chat_temporarily_unavailable"
        error_message = "تعذر إكمال المحادثة الآن بسبب عطل مؤقت في إحدى الخدمات. أعد المحاولة بعد قليل."
        # Keep the established HTTP 503 and detail.code fields for older clients,
        # while also returning the PRD's stable error envelope.
        return JSONResponse(
            status_code=503,
            content={
                "request_id": request_id,
                "status": "error",
                "simulated": False,
                "part": None,
                "question": {"text": req.message.strip() or None, "input_mode": req.input_mode},
                "safety_warnings": [],
                "answer": None,
                "sources": [],
                "validation": None,
                "abstention": None,
                "error": {"code": error_code, "message": error_message, "retryable": True},
                "detail": {"code": error_code, "message_ar": error_message},
            },
        )


def _attach_mvp_contract(response: ChatResponse, req: ChatRequest) -> ChatResponse:
    """Populate the stable PRD response envelope without changing legacy UI fields."""
    session = response.session
    component = session.identified_component if session else None
    manual_ref = session.manual_reference if session else None
    verified_source = (
        MvpSourceContract(manual=manual_ref.document_id, page=manual_ref.page_number)
        if manual_ref and manual_ref.verification_status == "verified"
        else None
    )
    warnings: list[MvpSafetyWarningContract] = []
    if session and session.safety_lockout:
        warnings = [
            MvpSafetyWarningContract(text=warning, source=verified_source)
            for warning in session.safety_lockout.warnings_ar
        ]
    answer = None
    if session and session.current_step and verified_source and session.procedure_available:
        answer = MvpAnswerContract(
            steps=[
                MvpAnswerStepContract(
                    order=session.current_step.step_number,
                    text=session.current_step.instruction_ar,
                    source=verified_source,
                )
            ]
        )
    validation = None
    if session:
        validation = MvpValidationContract(
            identity_confirmed=bool(component and component.confirmed),
            evidence_found=bool(verified_source),
            safety_shown_first=bool(session.safety_lockout or not session.current_step),
        )
    abstention = None
    if response.abstained:
        if session and session.requires_closer_inspection:
            code = "LOW_CONFIDENCE"
        elif session and component and component.confirmed and not verified_source:
            code = "NO_REFERENCE_IN_MANUAL"
        elif session and session.safety_lockout and session.safety_lockout.source_status != "verified":
            code = "WARNINGS_UNAVAILABLE"
        elif "السؤال" in response.message_ar or "question" in response.message_ar.lower():
            code = "QUESTION_AMBIGUOUS"
        elif not component:
            code = "PART_UNCERTAIN"
        else:
            code = "QUESTION_AMBIGUOUS"
        abstention = MvpAbstentionContract(
            reason_code=code,
            message=response.abstention_reason_ar or response.message_ar,
        )
    return response.model_copy(update={
        "status": "abstained" if response.abstained else "ok",
        "simulated": bool(session and session.simulated),
        "part": (
            MvpPartContract(
                name=component.arabic_name,
                confidence=component.confidence_score,
                confirmed=component.confirmed,
            )
            if component else None
        ),
        "question": MvpQuestionContract(text=req.message.strip() or None, input_mode=req.input_mode),
        "safety_warnings": warnings,
        "answer": answer,
        "sources": [verified_source] if verified_source else [],
        "validation": validation,
        "abstention": abstention,
        "error": None,
    })


async def _handle_chat(req: ChatRequest, request: Request) -> ChatResponse:
    """Handle chat and persist its text history in the authenticated user's scope."""
    user = getattr(request.state, "auth_user", None)
    if user is None:
        return await get_chat_service().handle(req)

    message = (req.message or "").strip()
    has_image = bool(req.image_base64)
    if not message and not has_image:
        return await get_chat_service().handle(req)

    store = get_conversation_store()
    conversation_id = req.conversation_id
    if conversation_id:
        if store.get_owned(user.id, conversation_id) is None:
            raise HTTPException(status_code=404, detail={
                "code": "conversation_not_found",
                "message_ar": "المحادثة غير موجودة أو لا تملك صلاحية الوصول إليها.",
            })
    else:
        conversation = store.create(user.id)
        conversation_id = conversation["id"]

    history = store.history_for_model(user.id, conversation_id, limit=12)
    if history is None:
        raise HTTPException(status_code=404, detail={
            "code": "conversation_not_found",
            "message_ar": "المحادثة غير موجودة أو لا تملك صلاحية الوصول إليها.",
        })

    request_with_history = req.model_copy(
        update={
            "conversation_id": conversation_id,
            "history": [ChatTurn(**item) for item in history],
        }
    )
    response = await get_chat_service().handle(request_with_history)

    stored_user_text = message or (
        "أرسل صورة لطلب تحديد قطعة." if req.mode == "identify" else "أرسل صورة للمحادثة."
    )
    store.append_message(
        user.id,
        conversation_id,
        "user",
        stored_user_text,
        has_image=has_image,
    )
    store.append_message(
        user.id,
        conversation_id,
        "assistant",
        response.message_ar,
        source=response.source,
    )
    response.conversation_id = conversation_id
    return response
