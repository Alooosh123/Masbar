from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.domain.enums import (
    CueType,
    IdentificationSource,
    Intent,
    SafetySeverity,
    SessionState,
)


class EquipmentSummary(BaseModel):
    equipment_family: str
    manufacturer: str
    component_count: int
    data_status: str


class ComponentSummary(BaseModel):
    part_number: str
    english_name: str
    arabic_name: str
    equipment_models: list[str]
    verification_status: str


class SessionCreateRequest(BaseModel):
    equipment_model: str = Field(..., min_length=2)


class IdentifyRequest(BaseModel):
    part_number: str | None = None
    transcript: str | None = None
    image_base64: str | None = None
    visual_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    bounding_box: tuple[float, float, float, float] | None = None


class LotoConfirmRequest(BaseModel):
    confirmed_item_ids: list[str] = Field(default_factory=list)
    technician_note: str | None = None


class StepActionRequest(BaseModel):
    action: Literal["next", "prev", "repeat", "goto"] = "next"
    step_index: int | None = Field(default=None, ge=1)


class AskRequest(BaseModel):
    transcript: str = Field(..., min_length=1)


class TorqueSpecification(BaseModel):
    value_nm: float
    value_lbft: float
    tightening_sequence: str | None = None
    verified_from_manual: bool = False
    source_document_id: str
    source_page: int
    source_status: str = "sample"


class IdentifiedComponent(BaseModel):
    part_number: str
    english_name: str
    arabic_name: str
    confidence_score: float
    bounding_box_2d: tuple[float, float, float, float]
    anchor_3d_offset: dict[str, float] = Field(
        default_factory=lambda: {"x": 0.0, "y": 0.0, "z": 0.0}
    )
    identification_source: IdentificationSource
    verification_status: str = "sample"
    confirmed: bool = False


class ARVisualCue(BaseModel):
    cue_type: CueType
    direction: str | None = None
    color_hex: str = "#F59E0B"
    label_ar: str | None = None


class MaintenanceStep(BaseModel):
    step_number: int
    total_steps: int
    instruction_ar: str
    tool_required_ar: str
    torque_spec: TorqueSpecification | None = None
    warning_ar: str | None = None
    verification_ar: str | None = None
    ar_visual_cue: ARVisualCue


class ManualReference(BaseModel):
    document_id: str
    page_number: int
    section_title: str
    verification_status: str


class SafetyChecklistItemState(BaseModel):
    id: str
    label_ar: str
    confirmed: bool = False


class SafetyLockoutProtocol(BaseModel):
    severity: SafetySeverity
    loto_required: bool
    warnings_ar: list[str]
    checklist: list[SafetyChecklistItemState] = Field(default_factory=list)
    acknowledged_by_technician: bool = False
    blocked_reason_ar: str | None = None
    source_status: Literal["verified", "unverified"] = "unverified"


class RetrievalCandidate(BaseModel):
    part_number: str
    arabic_name: str
    english_name: str
    score: float


class AuditEntry(BaseModel):
    id: str
    timestamp: datetime
    event: str
    detail_ar: str


class AssistantResponse(BaseModel):
    session_id: str
    identification_id: str | None = None
    state: SessionState
    equipment_model: str
    requires_closer_inspection: bool = False
    inspection_prompt_ar: str | None = None
    identified_component: IdentifiedComponent | None = None
    safety_lockout: SafetyLockoutProtocol | None = None
    current_step: MaintenanceStep | None = None
    manual_reference: ManualReference | None = None
    assistant_message_ar: str = ""
    next_actions_ar: list[str] = Field(default_factory=list)
    data_disclaimer_ar: str = ""
    retrieval_candidates: list[RetrievalCandidate] = Field(default_factory=list)
    last_intent: Intent | None = None
    procedure_available: bool = False
    procedure_blocked_reason_ar: str | None = None
    abstained: bool = False
    abstention_reason_ar: str | None = None
    simulated: bool = False


class SessionAuditResponse(BaseModel):
    session_id: str
    state: SessionState
    entries: list[AuditEntry]


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=4000)
    image_base64: str | None = None
    session_id: str | None = None
    conversation_id: str | None = Field(default=None, max_length=100)
    history: list[ChatTurn] = Field(default_factory=list)
    mode: Literal["auto", "describe", "identify"] = "auto"
    input_mode: Literal["voice", "text"] = "text"


class TtsRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1200)
    voice: str | None = None


class VoiceTranscribeResponse(BaseModel):
    transcript: str
    language: str
    provider: str


class MvpPartContract(BaseModel):
    name: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    confirmed: bool = False


class MvpQuestionContract(BaseModel):
    text: str | None = None
    input_mode: Literal["voice", "text"] = "text"


class MvpSourceContract(BaseModel):
    manual: str
    page: int


class MvpSafetyWarningContract(BaseModel):
    text: str
    source: MvpSourceContract | None = None


class MvpAnswerStepContract(BaseModel):
    order: int
    text: str
    source: MvpSourceContract | None = None


class MvpAnswerContract(BaseModel):
    steps: list[MvpAnswerStepContract] = Field(default_factory=list)


class MvpValidationContract(BaseModel):
    identity_confirmed: bool
    evidence_found: bool
    safety_shown_first: bool


class MvpAbstentionContract(BaseModel):
    reason_code: Literal[
        "IMAGE_UNCLEAR", "QUESTION_AMBIGUOUS", "PART_UNCERTAIN",
        "LOW_CONFIDENCE", "NO_REFERENCE_IN_MANUAL", "WARNINGS_UNAVAILABLE"
    ]
    message: str


class MvpErrorContract(BaseModel):
    code: str
    message: str
    retryable: bool


class ChatResponse(BaseModel):
    # Stable MVP response envelope; legacy fields remain for the existing UI.
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    status: Literal["ok", "abstained", "error"] = "ok"
    simulated: bool = False
    part: MvpPartContract | None = None
    question: MvpQuestionContract | None = None
    safety_warnings: list[MvpSafetyWarningContract] = Field(default_factory=list)
    answer: MvpAnswerContract | None = None
    sources: list[MvpSourceContract] = Field(default_factory=list)
    validation: MvpValidationContract | None = None
    abstention: MvpAbstentionContract | None = None
    error: MvpErrorContract | None = None
    message_ar: str
    conversation_id: str | None = None
    source: Literal["assistant", "general", "vision", "system"]
    action: Literal[
        "open_camera",
        "close_camera",
        "start_listening",
        "stop_listening",
    ] | None = None
    session: AssistantResponse | None = None
    equipment: list[EquipmentSummary] = Field(default_factory=list)
    components: list[ComponentSummary] = Field(default_factory=list)
    quick_replies: list[str] = Field(default_factory=list)
    abstained: bool = False
    abstention_reason_ar: str | None = None


class HealthResponse(BaseModel):
    status: str
    app_version: str
    components: int
    equipment: int
    vision_provider: str
    vision_ready: bool = False
    demo_mode: bool
    chat_provider: str = "disabled"
    chat_ready: bool = False
    asr_provider: str = "disabled"
    asr_ready: bool = False
    tts_provider: str = "disabled"
    tts_ready: bool = False
    manufacturers: int = 0
    manual_documents: int = 0
    manual_chunks: int = 0
    auth_required: bool = False


class ManufacturerSummary(BaseModel):
    id: str
    name_ar: str
    name_en: str
    country_ar: str
    official_url: str
    data_access: str
    models_count: int
    categories_ar: list[str] = Field(default_factory=list)
    notes_ar: str = ""
