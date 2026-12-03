from __future__ import annotations

import logging
import re

from app.adapters.chat.cohere_chat import CohereChatAdapter
from app.adapters.chat.gemini_chat import GeminiChatAdapter
from app.core.arabic import normalize_arabic, term_in_text, tokenize
from app.core.config import Settings
from app.domain.api_models import (
    AskRequest,
    ChatRequest,
    ChatResponse,
    ComponentSummary,
    EquipmentSummary,
    IdentifyRequest,
    MvpErrorContract,
    MvpPartContract,
    SessionCreateRequest,
)
from app.domain.enums import SessionState
from app.domain.kb import ComponentRecord
from app.knowledge.loader import KnowledgeBase
from app.knowledge.claim_validation import TARGET_PART, format_claim_answer, load_claims
from app.safety.guard import SafetyViolation
from app.safety.output import sanitize_user_facing_text
from app.services.assistant import AssistantService
from app.services.session import Session, SessionNotFound, SessionStore

logger = logging.getLogger(__name__)


def _vision_provider_failure(error: str | None) -> tuple[str, str, bool] | None:
    """Map provider/transport failures to safe, actionable UI errors.

    Deliberately does not classify normal visual outcomes such as no_match,
    OCR mismatch, or a candidate outside the catalog as provider failures.
    Raw provider messages are never returned to the browser.
    """
    if not error:
        return None

    value = error.strip().lower()
    provider_failure = (
        value.startswith("vision_provider_error")
        or value.startswith("vision_provider_http_")
        or value.startswith("vision_provider_timeout")
        or value.startswith("vision_provider_unavailable")
        or value.startswith("vision_internal_error")
        or value.startswith("provider_empty_")
        or value.startswith("provider_invalid_")
        or value == "invalid_provider_json"
    )
    if not provider_failure:
        return None

    status_match = re.search(r"http[_ -]?(\d{3})", value)
    status_code = int(status_match.group(1)) if status_match else None
    if status_code == 401:
        return (
            "vision_provider_auth_failed",
            "رفض مزوّد تحليل الصور بيانات المصادقة (HTTP 401). تحقّق من مفتاح مزوّد الرؤية المحدد في VISION_PROVIDER، ثم أعد المحاولة.",
            False,
        )
    if status_code == 402:
        return (
            "vision_provider_payment_required",
            "تعذّر تحليل الصورة لأن رصيد حساب OpenRouter أو حد الإنفاق للمفتاح غير كافٍ (HTTP 402). المشكلة مرتبطة بحدود الرصيد أو الإنفاق وليست بتوافق الصورة أو النموذج. أضف رصيدًا أو ارفع حد الإنفاق للمفتاح من إعدادات OpenRouter، ثم أعد المحاولة.",
            False,
        )
    if status_code == 403:
        return (
            "vision_provider_access_denied",
            "مزوّد تحليل الصور رفض الوصول (HTTP 403). تحقّق من صلاحية المفتاح وإتاحة النموذج لحساب المزوّد.",
            False,
        )
    if status_code == 404:
        return (
            "vision_model_endpoint_unavailable",
            "لم يجد OpenRouter نقطة استدلال نشطة للنموذج المحدد (HTTP 404). قد يكون معرّف النموذج موجودًا لكن لا يوجد مزوّد متاح حاليًا؛ استخدم نموذج رؤية له نقطة استدلال نشطة.",
            False,
        )
    if status_code == 429:
        return (
            "vision_provider_rate_limited",
            "وصل مزوّد تحليل الصور إلى حد الطلبات أو الحصة المتاحة (HTTP 429). انتظر قليلًا ثم أعد المحاولة أو راجع حصة الحساب.",
            True,
        )
    if status_code is not None and status_code >= 500:
        return (
            "vision_provider_unavailable",
            f"مزوّد تحليل الصور يواجه عطلًا مؤقتًا (HTTP {status_code}). أعد المحاولة بعد قليل.",
            True,
        )
    if status_code is not None and 400 <= status_code < 500:
        return (
            "vision_provider_request_rejected",
            f"رفض مزوّد تحليل الصور الطلب (HTTP {status_code}). تحقّق من إعداد النموذج وتوافق صيغة الطلب.",
            False,
        )
    if "timeout" in value:
        return (
            "vision_provider_timeout",
            "انتهت مهلة استجابة مزوّد تحليل الصور. تحقّق من الاتصال ثم أعد المحاولة.",
            True,
        )
    if value == "vision_internal_error":
        return (
            "vision_provider_unavailable",
            "تعذر إكمال طلب تحليل الصورة بسبب خطأ داخلي آمن. أعد المحاولة، وإذا تكرر الخطأ راجع سجل الخادم.",
            True,
        )
    if "empty" in value or "invalid" in value:
        return (
            "vision_provider_invalid_response",
            "استجاب مزوّد تحليل الصور بصيغة غير صالحة. أعد المحاولة، وإذا تكرر الخطأ راجع توافق النموذج.",
            True,
        )
    return (
        "vision_provider_unavailable",
        "تعذر الاتصال بمزوّد تحليل الصور أو استلام نتيجة صالحة. تحقّق من إعدادات المزوّد والاتصال ثم أعد المحاولة.",
        True,
    )


def _chat_provider_failure(error: str | None) -> tuple[str, str, bool]:
    """Convert provider failures into safe, actionable Arabic client errors.

    Provider response bodies and credentials are deliberately not forwarded.
    The HTTP status is sufficient to distinguish configuration, quota and
    transient service failures.
    """
    value = (error or "empty_reply").strip().lower()
    status_match = re.search(r"http[_ -]?(\d{3})", value)
    status_code = int(status_match.group(1)) if status_match else None

    if status_code == 401:
        return (
            "chat_provider_auth_failed",
            "رفض مزوّد المحادثة مفتاح المصادقة (HTTP 401). راجع مفتاح المزوّد المحدد في CHAT_PROVIDER دون مشاركة المفتاح مع أحد.",
            False,
        )
    if status_code == 403:
        return (
            "chat_provider_access_denied",
            "المزوّد رفض الوصول إلى خدمة المحادثة (HTTP 403). تحقق من صلاحية المفتاح وإتاحة النموذج للمشروع.",
            False,
        )
    if status_code == 404:
        return (
            "chat_model_not_found",
            "لم يعثر المزوّد على النموذج أو مسار API المحدد (HTTP 404). راجع اسم النموذج وعنوان API.",
            False,
        )
    if status_code == 429:
        return (
            "chat_provider_rate_limited",
            "وصل مزوّد المحادثة إلى حد الطلبات أو الحصة المتاحة (HTTP 429). راجع حدود الاستخدام أو أعد المحاولة لاحقًا.",
            True,
        )
    if status_code in {400, 422}:
        return (
            "chat_provider_request_rejected",
            f"رفض مزوّد المحادثة صيغة الطلب (HTTP {status_code}). تحقق من توافق النموذج ومعاملات الطلب مع واجهة API.",
            False,
        )
    if status_code is not None and status_code >= 500:
        return (
            "chat_provider_unavailable",
            f"مزوّد المحادثة يواجه عطلًا مؤقتًا (HTTP {status_code}). أعد المحاولة بعد قليل.",
            True,
        )
    if "timeout" in value or status_code == 408:
        return (
            "chat_provider_timeout",
            "انتهت مهلة انتظار رد مزوّد المحادثة. تحقق من الاتصال ثم أعد المحاولة.",
            True,
        )
    if "remoteprotocolerror" in value or "remote_protocol_error" in value:
        return (
            "chat_provider_remote_disconnected",
            "أغلق مزوّد المحادثة الاتصال قبل إكمال الإجابة. قد يكون الانقطاع من جهة المزوّد أو من مسار الشبكة بين الخادم والمزوّد.",
            True,
        )
    if "readerror" in value or "read_error" in value:
        return (
            "chat_provider_response_interrupted",
            "بدأ استلام إجابة المزوّد ثم انقطع تدفق البيانات قبل اكتماله. لم أعرض ردًا ناقصًا.",
            True,
        )
    if "writeerror" in value or "write_error" in value:
        return (
            "chat_provider_request_send_failed",
            "تعذر إرسال الطلب كاملًا إلى مزوّد المحادثة بسبب انقطاع في نقل البيانات.",
            True,
        )
    if "proxyerror" in value or "proxy_error" in value:
        return (
            "chat_provider_proxy_failed",
            "تعذر الوصول إلى مزوّد المحادثة عبر وسيط الشبكة المستخدم في الخادم. راجع إعدادات الاتصال الصادر.",
            True,
        )
    if "missing_auth_key" in value:
        return (
            "chat_provider_missing_auth_key",
            "مفتاح مزوّد المحادثة غير مضبوط في إعدادات الخادم. تحقّق من GEMINI_API_KEY أو COHERE_API_KEY بحسب قيمة CHAT_PROVIDER، وأدخل المفتاح في متغير Railway من دون إرساله في المحادثة.",
            False,
        )
    if "proxy_auth_header" in value:
        return (
            "chat_provider_proxy_header_failed",
            "ترويسة المصادقة الخاصة بوسيط الشبكة غير صالحة. افحص إعداد HTTP_PROXY أو HTTPS_PROXY في بيئة الخادم، ولا تغيّر مفتاح Gemini.",
            False,
        )
    if "invalid_auth_header" in value:
        return (
            "chat_provider_invalid_auth_header",
            "تعذّر تكوين ترويسة Authorization من قيمة المفتاح. أزل أي نص خارج المفتاح؛ الخادم ينظف الآن علامات الاقتباس الخارجية والمسافات وبادئة Bearer وصيغة GEMINI_API_KEY= تلقائيًا. لا تشارك المفتاح في المحادثة.",
            False,
        )
    if "unsupportedprotocol" in value or "invalid_url" in value:
        return (
            "chat_provider_invalid_endpoint",
            "عنوان خدمة المحادثة غير صالح أو يستخدم بروتوكول اتصال غير مدعوم. راجع عنوان API المحدد للمزوّد.",
            False,
        )
    if "proxy_auth_header" in value:
        return (
            "chat_provider_proxy_header_failed",
            "ترويسة المصادقة الخاصة بوسيط الشبكة غير صالحة. افحص إعداد HTTP_PROXY أو HTTPS_PROXY في بيئة الخادم، ولا تغيّر مفتاح Gemini.",
            False,
        )
    if "localprotocolerror" in value or "local_protocol_error" in value:
        return (
            "chat_provider_request_protocol_failed",
            "فشل تجهيز إحدى ترويسات HTTP محليًا قبل الإرسال. هذا ليس رفضًا من Gemini للمفتاح؛ افحص إعدادات الاتصال الصادر والوسيط في الخادم.",
            True,
        )
    if "closeerror" in value or "connection_closed" in value:
        return (
            "chat_provider_connection_closed",
            "أُغلق اتصال الخادم أثناء تبادل البيانات مع مزوّد المحادثة. تحقق من وسيط الشبكة والاتصال الصادر.",
            True,
        )
    if "decodingerror" in value or "decoding_error" in value:
        return (
            "chat_provider_invalid_response",
            "وصلت بيانات من مزوّد المحادثة لكن تعذر فك ترميزها. قد يكون السبب وسيط شبكة أو استجابة غير مكتملة.",
            True,
        )
    if value.startswith("chat_provider_error: request_"):
        return (
            "chat_provider_request_failed",
            "فشل طلب الاتصال بمزوّد المحادثة قبل استلام استجابة HTTP صالحة. راجع إعدادات الاتصال الصادر في الخادم.",
            True,
        )
    if any(kind in value for kind in ("connect_error", "network_error", "ssl_error", "sslerror")):
        return (
            "chat_provider_connection_failed",
            "تعذر إنشاء اتصال بين الخادم ومزوّد المحادثة. افحص اتصال الخادم الصادر وإعداد DNS/TLS وعنوان API، ثم أعد المحاولة.",
            True,
        )
    if any(kind in value for kind in ("protocol_error", "read_error", "write_error")):
        return (
            "chat_provider_transport_failed",
            "تعذر إكمال نقل البيانات بين الخادم ومزوّد المحادثة. لم يتم عرض رد ناقص أو غير مكتمل.",
            True,
        )
    if any(kind in value for kind in ("invalid_response", "decoding_error", "valueerror", "typeerror")):
        return (
            "chat_provider_invalid_response",
            "وصل رد من المزوّد لكن تعذرت قراءة بنيته. تحقق من توافق واجهة API والنموذج المحدد.",
            True,
        )
    if "unexpected_" in value or value.endswith("unexpected"):
        return (
            "chat_provider_internal_error",
            "حدث خطأ داخلي أثناء معالجة استجابة مزوّد المحادثة. راجع سجل الخادم باستخدام معرّف الطلب، دون تسجيل بيانات الاعتماد.",
            True,
        )
    if "empty" in value or not error:
        return (
            "chat_provider_invalid_response",
            "وصل رد فارغ أو غير صالح من مزوّد المحادثة. تحقق من توافق النموذج ثم أعد المحاولة.",
            True,
        )
    return (
        "chat_provider_unavailable",
        "تعذر الاتصال بمزوّد المحادثة أو استلام إجابة صالحة. تحقق من إعداد المزوّد والاتصال ثم أعد المحاولة.",
        True,
    )


_STATE_AR: dict[SessionState, str] = {
    SessionState.CREATED: "بانتظار تحديد القطعة",
    SessionState.IDENTIFIED: "تم التحديد",
    SessionState.AWAITING_LOTO: "بانتظار تأكيد العزل",
    SessionState.READY: "جاهز للتنفيذ",
    SessionState.IN_PROGRESS: "قيد التنفيذ",
    SessionState.COMPLETED: "مكتمل",
}

# Aliases are matched after Arabic normalization (ة → ه, أ/إ/آ → ا).
_EQUIPMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "Caterpillar C15 ACERT": (
        "c15",
        "acert",
        "محرك c15",
        "كاتربلر c15",
        "محرك الديزل c15",
    ),
    "Siemens S7-1200 Control Panel": (
        "s7",
        "s7-1200",
        "s7 1200",
        "siemens",
        "سيمنز",
        "لوحه التحكم",
        "لوحه كهربائيه",
        "control panel",
    ),
}

_OPEN_CAMERA_VERBS = {"افتح", "فتح", "شغل", "شغلي", "ابدأ", "التقط", "خذ", "صور"}
_CLOSE_CAMERA_VERBS = {"اغلق", "غلق", "اقفل", "سكر", "اطفي", "اوقف", "أغلق"}
_START_MIC_WORDS = {"ميكروفون", "مايك", "استمع", "اسمع", "اسمعني", "ابدأ"}
_STOP_MIC_WORDS = {"اوقف", "اطفي", "اغلق", "سكر", "اسكت", "توقف", "كفى"}
_CLOSE_WORDS = {"اغلق", "غلق", "اقفل", "سكر", "اطفي", "اوقف"}

_GROUNDED_TERMS = (
    # Torque and fastening values
    "عزم",
    "عزم الشد",
    "نيوتن",
    "رطل",
    "torque",
    # Procedure and steps
    "خطوه",
    "خطوات",
    "step",
    "افك",
    "فك",
    "فكها",
    "فكه",
    "تركيب",
    "اركب",
    "استبدال",
    "استبدل",
    "اغير",
    "تغيير",
    "اصلاح",
    "كيف اصلح",
    "ضغط منخفض",
    "ضغط عالي",
    "ضعف ضغط",
    "تسريب زيت",
    "تسرب زيت",
    "تهريب",
    "حراره عاليه",
    "ارتفاع الحراره",
    "سخونه",
    "سخونة",
    "اهتزاز غير طبيعي",
    "صوت غريب",
    "رائحه احتراق",
    "دخان",
    "المحرك لا يعمل",
    "ما يشتغل",
    "المضخه متوقفه",
    "لا يدور",
    "leak",
    "pressure drop",
    "low pressure",
    "overheating",
    "abnormal vibration",
    "unusual noise",
    "burning smell",
    "smoke",
    "not starting",
    "not running",
    "malfunction",
    "fault",
    "repair",
    "troubleshoot",
    "اجراء",
    "اجراءات",
    "طريقه فك",
    "طريقه تركيب",
    "طريقه استبدال",
    "طريقه عزل",
    "كيف افك",
    "كيف اركب",
    "كيف اغير",
    "افصل",
    "وصل",
    "اربط",
    "ربط",
    "اشد",
    # Safety and LOTO
    "سلامه",
    "عزل",
    "لوتو",
    "قفل",
    "تحذير",
    "تحذيرات",
    "خطر",
    "مخاطر",
    "loto",
    "تم العزل",
    "اكملت العزل",
    "قفلت",
    # Part identity
    "رقم القطعه",
    "رقم قطع",
    "part number",
)

_COMMAND_STOPWORDS = {
    "حدد",
    "تحديد",
    "تعرف",
    "اعرف",
    "القطعه",
    "قطعه",
    "من",
    "فضلك",
    "لو",
    "سمحت",
    "هذه",
    "هذا",
    "الصوره",
    "صوره",
    "في",
    "على",
    "علي",
    "كاميرا",
    "افتح",
    "الان",
    "لي",
    "هل",
    "يمكنك",
    "اريد",
    "ابغى",
    "ابي",
    "هيا",
    "قم",
}

_HELP_TERMS = ("مساعده", "مساعدة", "help", "ماذا تستطيع", "وش تستطيع", "شنو تقدر")


class ChatService:
    """Conversation orchestration on top of the deterministic maintenance engine.

    The LLM handles general conversation, free-form image description and
    evidence-grounded non-operational manual Q&A. Torque values, maintenance
    steps, part numbers and LOTO rules remain controlled by the verified
    knowledge base and never become executable through manual RAG alone.
    """

    def __init__(
        self,
        assistant: AssistantService,
        kb: KnowledgeBase,
        store: SessionStore,
        chat: CohereChatAdapter | GeminiChatAdapter | None,
        settings: Settings,
    ):
        self.assistant = assistant
        self.kb = kb
        self.store = store
        self.chat = chat
        self.settings = settings

    # ------------------------------------------------------------------ public
    async def handle(self, req: ChatRequest) -> ChatResponse:
        message = (req.message or "").strip()
        session = self._load_session(req.session_id)
        has_image = bool(req.image_base64)

        if not message and not has_image:
            return self._welcome()

        # Every uploaded image starts component identification. Legacy describe mode
        # is intentionally routed here too; no unsolicited visual report is generated.
        if has_image:
            return await self._identify(req, session, message, from_image=True)

        if self._is_close_camera(message):
            return ChatResponse(
                message_ar="تم إغلاق الكاميرا. يمكنك متابعة المحادثة أو كتابة طلبك.",
                source="system",
                action="close_camera",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
            )

        if self._is_open_camera(message):
            return ChatResponse(
                message_ar=(
                    "فتحت الكاميرا داخل المحادثة. وجّهها نحو القطعة، ثم اختر "
                    "«التقاط صورة» لقراءة رقم القطعة ومطابقتها مع قاعدة المعرفة."
                ),
                source="system",
                action="open_camera",
                session=self._safe_session(session),
                quick_replies=["حدد القطعة", "ما المعدات المتاحة؟"],
            )

        if self._is_stop_listening(message):
            return ChatResponse(
                message_ar="أوقفت الاستماع. يمكنك الكتابة أو الضغط على الميكروفون متى أردت.",
                source="system",
                action="stop_listening",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
            )

        if self._is_start_listening(message):
            return ChatResponse(
                message_ar="الميكروفون جاهز. تكلّم الآن وسأحوّل كلامك إلى طلب.",
                source="system",
                action="start_listening",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
            )

        if self._is_help(message):
            return self._help(session)

        if session is not None and session.part_number:
            explicitly_named_part = self._find_part(message)
            if explicitly_named_part is not None and explicitly_named_part.part_number != session.part_number:
                return await self._identify(req, session, message, from_image=False)

        # Manual search and generation are opt-in and protected by authenticated
        # API access. The ingestion route independently enforces owner/admin roles.
        if self._is_manual_search(message):
            if session is not None and session.part_number and not session.part_confirmed:
                return self._component_confirmation_required(session)
            if not self.settings.manual_search_available:
                return ChatResponse(
                    message_ar=(
                        "بحث الكتيبات معطل افتراضياً لحماية محتوى الأدلة. لا تعرض الخادم للإنترنت قبل إضافة المصادقة والصلاحيات؛ لم أقدم معلومات صيانة غير موثقة."
                    ),
                    source="system",
                    session=self._safe_session(session),
                    quick_replies=self._base_quick_replies(session),
                    abstained=True,
                    abstention_reason_ar="خدمة البحث في الكتيبات غير مفعلة.",
                )
            return await self._manual_search_reply(session, message)

        if any(
            term_in_text(normalize_arabic(message), term)
            for term in ("تم العزل", "اكملت العزل", "أكملت العزل", "loto complete", "confirm loto")
        ):
            return self._grounded_reply(session, message)

        # Component-specific questions use the active component and only the
        # evidence category requested by the user.
        categories = self._question_categories(message)
        if categories:
            if session is not None and session.part_number:
                return await self._question_driven_reply(session, message)
            mentioned_part = self._find_part(message)
            if mentioned_part is not None:
                claim_reply = self._structured_claim_reply(message, None)
                if claim_reply is not None:
                    return claim_reply
                return await self._identify(req, session, message, from_image=False)
            if categories == {"function"}:
                return await self._general_reply(req, session, message)
            return self._needs_component_context(session, message)

        # Safety-critical deterministic commands continue through the existing
        # verified knowledge/safety gate.
        if self._needs_grounded_answer(message):
            return self._grounded_reply(session, message)

        if self._is_manufacturer_list(message):
            return self._manufacturer_catalog(session)

        if self._is_oem_data_question(message):
            return self._oem_data_status(session)

        if self._is_equipment_list(message):
            return self._equipment_catalog()

        if self._is_component_list(message):
            return self._component_catalog(session)

        if self._is_start_session(message):
            return self._start_session(message, session)

        if self._wants_identify(message):
            return await self._identify(req, session, message, from_image=has_image)

        if has_image:
            # Images are identification inputs in the MVP; never fall back to
            # general-purpose image chat/description.
            return await self._identify(req, session, message, from_image=True)

        part = self._find_part(message)
        if part is not None:
            return await self._identify(req, session, message, from_image=False)

        return await self._general_reply(req, session, message)

    # --------------------------------------------------------------- greetings
    def _welcome(self) -> ChatResponse:
        equipment = self.assistant.list_equipment()
        return ChatResponse(
            message_ar=(
                "مرحبًا! أنا مسبار. أساعدك في تحديد المعدات المدعومة من الصورة، "
                "ثم أبحث عن معلومات الصيانة في دليل OEM المطابق. إذا كانت الصورة أو الأدلة غير كافية، "
                "سأوضح ذلك دون تخمين.\n\nابدأ بالتقاط صورة واضحة للمعدة."
            ),
            source="system",
            equipment=equipment,
            quick_replies=self._equipment_quick_replies(equipment)
            + ["افتح الكاميرا", "شغّل الميكروفون"],
        )

    def _help(self, session: Session | None) -> ChatResponse:
        return ChatResponse(
            message_ar=(
                "يمكنني تنفيذ هذه الطلبات من داخل المحادثة:\n"
                "• التقط صورة للمعدة لتحديدها ثم أكد النتيجة\n"
                "• اسأل سؤال صيانة بعد تأكيد المعدة\n"
                "• «ابحث في الكتيبات عن …» لاسترجاع مقتطفات الدليل المطابق\n"
                "• «تحذيرات السلامة»، «كم العزم؟»، «الخطوة التالية»\n\n"
                "أسئلة العزم والفك والعزل لا يجيب عنها إلا محرك قاعدة المعرفة "
                "بعد تحديد المعدة والقطعة."
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
        )

    # ---------------------------------------------------------------- catalogs
    def _equipment_catalog(self) -> ChatResponse:
        equipment = self.assistant.list_equipment()
        return ChatResponse(
            message_ar=self._equipment_text(equipment),
            source="system",
            equipment=equipment,
            quick_replies=self._equipment_quick_replies(equipment),
        )

    def _manufacturer_catalog(self, session: Session | None = None) -> ChatResponse:
        # Imported lazily to avoid a deps <-> chat import cycle.
        from app.deps import get_oem_registry

        registry = get_oem_registry()
        lines = [
            f"• {item.name_ar} ({item.name_en}) — {item.country_ar} — "
            f"{len(item.model_families)} عائلات موديلات"
            for item in registry.manufacturers
        ]
        return ChatResponse(
            message_ar=(
                f"سجل مصادر OEM الرسمي يحتوي {registry.count} شركة من مصنّعي "
                "المعدات الثقيلة:\n"
                + "\n".join(lines)
                + "\n\nهذه روابط وموديلات كتالوج عامة من المواقع الرسمية. "
                "قيم العزم وخطوات الفك وبنود LOTO لا تُعرض إلا بعد استيراد "
                "كتيب خدمة OEM معتمد ومُتحقق منه."
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=[
                "ما المعدات المتاحة؟",
                "كيف أضيف بيانات OEM؟",
                "افتح الكاميرا",
            ],
        )

    def _oem_data_status(self, session: Session | None) -> ChatResponse:
        from app.deps import get_oem_registry

        registry = get_oem_registry()
        sample_count = len(self.kb.components)
        return ChatResponse(
            message_ar=(
                f"حالة البيانات الآن:\n"
                f"• سجل OEM الرسمي: {registry.count} شركة مع روابط المواقع "
                "الرسمية وعائلات الموديلات.\n"
                f"• قاعدة الصيانة الحالية: {sample_count} قطعة تجريبية "
                "(data_status=sample) وليست كتيبات مصنّع.\n\n"
                "لا يمكن استبدال العزم وخطوات الفك وLOTO ببيانات «حقيقية» دون "
                "كتيب خدمة OEM معتمد. أضفت مسار استيراد يرفض أي سجل بلا "
                "source_document_id وsource_page وverified_from_manual=true. "
                "راجع docs/OEM_DATA.md."
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=[
                "ما الشركات المتاحة؟",
                "ما المعدات المتاحة؟",
                "افتح الكاميرا",
            ],
        )

    def _component_catalog(self, session: Session | None) -> ChatResponse:
        if session is None:
            return self._ask_for_equipment("لعرض القطع المسجلة، اختر المعدة أولًا:")
        components = self._component_summaries(session.equipment_model)
        if not components:
            return self._system_reply(
                "لا توجد قطع مسجلة لهذه المعدة في قاعدة البيانات.", session
            )
        lines = [
            f"• {item.part_number} — {item.arabic_name} ({item.english_name})"
            for item in components
        ]
        return ChatResponse(
            message_ar=(
                f"القطع المسجلة لمعدة {session.equipment_model} ({len(components)}):\n"
                + "\n".join(lines)
                + "\nاختر قطعة بالضغط على الزر أو اكتب رقمها."
            ),
            source="system",
            session=self._safe_session(session),
            components=components,
            quick_replies=[f"حدد القطعة {item.part_number}" for item in components[:6]]
            + ["افتح الكاميرا"],
        )

    def _start_session(self, message: str, session: Session | None) -> ChatResponse:
        equipment_name = self._find_equipment(message)
        if equipment_name is None:
            if "320d" in normalize_arabic(message):
                return self._ask_for_equipment(
                    "Caterpillar 320D غير مدعومة في مسبار وتم حذفها من الكتالوج. اختر معدة مدعومة:",
                    abstained=True,
                    reason="المعدة المطلوبة Caterpillar 320D غير مدعومة.",
                )
            prefix = "لبدء جلسة، اختر المعدة أولًا:"
            if session is not None:
                prefix = (
                    f"لديك جلسة حالية على {session.equipment_model}. "
                    "لبدء جلسة جديدة اختر المعدة:"
                )
            return self._ask_for_equipment(prefix)

        try:
            created = self.assistant.create_session(
                SessionCreateRequest(equipment_model=equipment_name)
            )
        except SafetyViolation as exc:
            return self._system_reply(exc.message_ar, session)

        return ChatResponse(
            message_ar=(
                f"بدأت جلسة صيانة على {equipment_name}.\n"
                "حدد القطعة الآن: افتح الكاميرا والتقط صورة، أو اكتب رقم القطعة/اسمها."
            ),
            source="assistant",
            session=created,
            quick_replies=[
                "اعرض القطع",
                "افتح الكاميرا",
                "ما المعدات المتاحة؟",
            ],
        )

    # ------------------------------------------------------------- identification
    async def _identify(
        self,
        req: ChatRequest,
        session: Session | None,
        message: str,
        from_image: bool,
    ) -> ChatResponse:
        if req.image_base64:
            hint = message if self._has_descriptive_text(message) else None
            equipment_hint = self._find_equipment(message)
            try:
                response, vision = await self.assistant.identify_from_image(
                    req.image_base64,
                    hint=hint,
                    equipment_model=equipment_hint,
                )
            except Exception:
                logger.exception("Image-first component identification failed")
                return ChatResponse(
                    message_ar="تعذر إكمال تحديد المكوّن من الصورة. أعد المحاولة بصورة أوضح.",
                    source="vision",
                    session=None,
                    abstained=True,
                    abstention_reason_ar="تعذر تنفيذ مطابقة الصورة مع قاعدة المعرفة.",
                )

            if response is None:
                provider_failure = _vision_provider_failure(vision.error)
                if provider_failure is not None:
                    error_code, error_message, retryable = provider_failure
                    logger.warning("Image provider request failed: code=%s", error_code)
                    return ChatResponse(
                        status="error",
                        message_ar=error_message,
                        source="system",
                        session=None,
                        error=MvpErrorContract(
                            code=error_code,
                            message=error_message,
                            retryable=retryable,
                        ),
                        quick_replies=["أعد إرسال الصورة"],
                    )

                evidence = []
                if vision.observed_part_number:
                    evidence.append(f"قراءة OCR: {vision.observed_part_number} — قراءة مرئية تحتاج مراجعة.")
                if vision.manufacturer:
                    evidence.append(f"الشركة المقروءة من الملصق: {vision.manufacturer}.")
                if vision.visible_markings:
                    evidence.append("العلامات المقروءة: " + "، ".join(vision.visible_markings[:5]) + ".")

                candidate_components = []
                if vision.candidate_part_numbers:
                    for part_number in vision.candidate_part_numbers[:3]:
                        record = self.kb.get_component(part_number)
                        if record is None:
                            continue
                        candidate_components.append(
                            ComponentSummary(
                                part_number=record.part_number,
                                english_name=record.english_name,
                                arabic_name=record.arabic_name,
                                equipment_models=record.equipment_models,
                                verification_status=self.kb.data_status_for(record.part_number),
                            )
                        )

                # Open-world fallback: report a visual identification even when the
                # component has no catalog record. This never creates a maintenance session.
                if vision.is_component is True and (
                    vision.visual_name or vision.visual_name_ar or vision.visual_description
                ):
                    name = vision.visual_name_ar or vision.visual_name or "مكوّن صناعي غير مسجل"
                    details = [
                        f"التصنيف المرئي: {vision.component_category}"
                        if vision.component_category else None,
                        f"الاسم المحتمل: {vision.visual_name} / {vision.visual_name_ar}"
                        if vision.visual_name and vision.visual_name_ar else None,
                        f"الوظيفة المحتملة: {vision.likely_function}"
                        if vision.likely_function else None,
                        f"الوصف: {vision.visual_description}"
                        if vision.visual_description else None,
                        ("الخصائص الظاهرة: " + "، ".join(vision.visible_features))
                        if vision.visible_features else None,
                    ]
                    details = [item for item in details if item]
                    message_ar = (
                        f"تمكن النموذج من التعرف بصرياً على: {name}. "
                        "لم أعثر على سجل مطابق في قاعدة بيانات مسبار؛ لذلك فهذا وصف بصري مبدئي "
                        "وليس إثباتاً لرقم القطعة أو الشركة أو التوافق."
                    )
                    if details:
                        message_ar += "\n\nتفاصيل التحليل:\n" + "\n".join(details)
                    if evidence:
                        message_ar += "\n\nالأدلة المقروءة من الصورة:\n" + "\n".join(evidence)
                    message_ar += (
                        "\n\nيمكنك إرسال صورة الملصق أو رقم القطعة للتحقق منها. "
                        "لن أعرض تعليمات صيانة لهذا المكوّن قبل العثور على دليل OEM مطابق ومعتمد."
                    )
                    return ChatResponse(
                        message_ar=message_ar,
                        source="vision",
                        part=MvpPartContract(
                            name=name,
                            confidence=vision.confidence,
                            confirmed=False,
                        ),
                        abstained=False,
                        quick_replies=["إعادة التقاط الصورة", "أرسل رقم القطعة", "ابحث عن دليل هذا المكوّن"],
                    )

                if candidate_components:
                    message_ar = (
                        "لم أستطع تأكيد هوية المكوّن من العلامات الظاهرة. "
                        "وجدت سجلات محتملة من كتالوج مسبار؛ هذه ترشيحات أولية وليست تحديدًا مؤكدًا. "
                        "اختر المرشح الأقرب إلى القطعة أو أعد تصوير لوحة البيانات."
                    )
                    if evidence:
                        message_ar += "\n\nالأدلة المقروءة:\n" + "\n".join(evidence)
                    return ChatResponse(
                        message_ar=message_ar,
                        source="vision",
                        components=candidate_components,
                        abstained=False,
                        quick_replies=["إعادة التقاط الصورة"],
                    )

                message_ar = (
                    "تعذّر الحسم التلقائي لعدم توفر علامة واضحة أو رقم قطعة مقروء في الصورة، "
                    "ولن أستنتج الهوية من الشكل وحده.\n\n"
                    "لتحسين دقة التعرّف:\n"
                    "• وجّه الكاميرا مباشرة نحو لوحة البيانات أو رقم القطعة المحفور.\n"
                    "• زِد الإضاءة وتجنّب الانعكاس أو الاهتزاز، أو اكتب رقم القطعة نصًا."
                )
                if evidence:
                    message_ar += "\n\nالأدلة المقروءة:\n" + "\n".join(evidence)
                return ChatResponse(
                    message_ar=message_ar,
                    source="vision",
                    session=None,
                    abstained=True,
                    abstention_reason_ar="لم تتوفر أدلة كافية لتحديد مرشح من كتالوج مسبار.",
                    quick_replies=["إعادة التقاط الصورة", "أرسل رقم القطعة", "ما المعدات المتاحة؟"],
                )

            identified = response.identified_component
            evidence_lines = []
            if vision.observed_part_number:
                evidence_lines.append(
                    f"قراءة OCR: {vision.observed_part_number} — نص مرئي مستخرج، وليس إثبات توافق."
                )
            if vision.manufacturer:
                evidence_lines.append(f"الشركة الظاهرة على الملصق: {vision.manufacturer}.")
            if vision.visible_markings:
                evidence_lines.append("علامات أخرى مقروءة: " + "، ".join(vision.visible_markings[:5]) + ".")
            if identified is not None:
                record = self.kb.get_component(identified.part_number)
                status = "PRELIMINARY" if record and record.notes_ar and "أولية" in record.notes_ar else (
                    "VERIFIED" if identified.verification_status == "verified" else "UNVERIFIED"
                )
                evidence_lines.append(
                    f"مطابقة قاعدة المعرفة: {identified.arabic_name} ({identified.part_number}) — حالة الهوية: {status}."
                )
                evidence_lines.append(
                    "المطابقة المرئية اقتراح يحتاج تأكيدك؛ ولا تثبت وحدها توافق القطعة مع معدة أو محرك."
                )
            message_ar = response.assistant_message_ar
            if evidence_lines:
                message_ar += "\n\nأدلة التحديد:\n" + "\n".join(evidence_lines)
            if response.requires_closer_inspection:
                message_ar += "\n\nأعد تصوير الملصق أو رقم القطعة بوضوح قبل المتابعة."
            else:
                message_ar += "\n\nراجع بطاقة المكوّن وأكد الهوية، ثم أخبرني: ما الذي تريد معرفته عنه؟"
            action = "open_camera" if response.requires_closer_inspection else None
            return ChatResponse(
                message_ar=message_ar,
                source="vision",
                action=action,
                session=response,
                quick_replies=(
                    ["إعادة التقاط الصورة"]
                    if response.requires_closer_inspection
                    else ["كيف أشخّص عطلًا؟", "ما مواصفاته الفنية؟", "ما معلومات الصيانة المتاحة؟"]
                ),
                abstained=response.requires_closer_inspection,
                abstention_reason_ar=response.inspection_prompt_ar,
            )

        part = self._find_part(message)
        if session is None:
            equipment_name = self._find_equipment(message)
            if part is not None and part.equipment_models:
                equipment_name = part.equipment_models[0]
            if equipment_name is None:
                return self._ask_for_equipment("لتحديد القطعة، اختر المعدة أو اكتب رقم القطعة.")
            session = self.store.create(equipment_name)

        if part is not None:
            payload = IdentifyRequest(part_number=part.part_number)
        elif self._has_descriptive_text(message):
            payload = IdentifyRequest(transcript=message)
        else:
            return ChatResponse(
                message_ar="لتحديد القطعة أحتاج صورة واضحة أو رقم القطعة/اسمها. افتح الكاميرا لالتقاط صورة.",
                source="system",
                action="open_camera",
                session=self._safe_session(session),
                quick_replies=["اعرض القطع", "ما المعدات المتاحة؟"],
            )

        try:
            response = await self.assistant.identify(session.id, payload)
        except SafetyViolation as exc:
            return ChatResponse(
                message_ar=exc.message_ar,
                source="assistant",
                session=self._safe_session(session),
                quick_replies=["ما المعدات المتاحة؟", "اعرض القطع"],
                abstained=True,
                abstention_reason_ar=exc.message_ar,
            )
        except Exception:
            logger.exception("Unexpected identification failure")
            return self._system_reply(
                "تعذر إكمال التحديد الآن. أعد المحاولة أو اختر القطعة يدويًا.",
                session,
            )

        quick = self._session_quick_replies(response)
        action = "open_camera" if response.requires_closer_inspection else None
        return ChatResponse(
            message_ar=response.assistant_message_ar,
            source="assistant",
            action=action,
            session=response,
            quick_replies=quick,
            abstained=response.requires_closer_inspection,
            abstention_reason_ar=response.inspection_prompt_ar,
        )

    # --------------------------------------------------------------- description
    async def _describe(
        self, req: ChatRequest, session: Session | None, message: str
    ) -> ChatResponse:
        # Backward-compatible method name; image uploads are identification-only.
        return await self._identify(req, session, message, from_image=True)

    # ------------------------------------------------------------- manual search
    def _is_manual_search(self, message: str) -> bool:
        normalized = normalize_arabic(message)
        has_manual = any(
            term_in_text(normalized, term)
            for term in ("الكتيبات", "الكتيب", "الدليل", "manual", "manuals")
        )
        has_search = any(
            term_in_text(normalized, term)
            for term in (
                "ابحث", "بحث", "دور", "فتش", "اسال", "جاوب", "سؤال",
                "ما", "ماذا", "كم", "كيف", "اين", "هل", "اشرح", "وضح",
                "what", "which", "how", "where", "when", "why", "explain",
                "describe", "specs", "specification", "search", "find", "ask",
            )
        )
        return has_manual and has_search

    async def _manual_search_reply(
        self, session: Session | None, message: str
    ) -> ChatResponse:
        from app.deps import get_manual_library

        patterns = (
            r"ابحث\s+في\s+الكتيبات?\s+(?:عن|حول)\s+",
            r"ابحث\s+في\s+الدليل\s+(?:عن|حول)\s+",
            r"ابحث\s+بالكتيب\s+(?:عن|حول)\s+",
            r"(?:اسأل|اسال)\s+(?:في\s+)?الكتيبات?\s+(?:عن|حول)\s+",
            r"(?:search|find|ask)\s+(?:in\s+)?manuals?\s+(?:for|about)\s+",
        )
        query = message
        for pattern in patterns:
            query, count = re.subn(pattern, "", query, count=1, flags=re.IGNORECASE)
            if count:
                break
        query = query.strip(" ؟?،,:;")
        if len(query) < 2:
            return self._system_reply("اكتب السؤال الفني الذي تريد البحث عنه.", session)

        categories = self._question_categories(query)
        procedure_categories = {"repair", "removal", "installation", "maintenance", "safety"}
        if categories.intersection(procedure_categories):
            if session is None or session.part_number is None:
                return self._needs_component_context(session, query)
            if not session.part_confirmed:
                return self._component_confirmation_required(session)
            active_record = self._record(session)
            if active_record is None:
                return self._needs_component_context(session, query)
            # The catalog record may be preliminary while an imported, exact-
            # component OEM manual is independently VERIFIED. Preserve the
            # existing LOTO gate for verified catalog procedures, but do not
            # block evidence retrieval before checking the manual index.
            if self.assistant.guard.procedure_is_verified(active_record):
                gate_reply = self._procedure_gate_reply(session, active_record)
                if gate_reply is not None:
                    return gate_reply

        library = get_manual_library()
        if not library.documents:
            return ChatResponse(
                message_ar=(
                    "NOT FOUND — لا توجد مقاطع كتيبات مفهرسة متاحة لهذا الطلب. "
                    "يلزم دليل OEM مطابق للمكوّن والمعدة."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="لم توجد وثائق مفهرسة متاحة.",
            )

        record = self._record(session) if session is not None else None
        component_terms = None
        if record is not None:
            component_terms = [
                record.part_number,
                record.english_name,
                record.arabic_name,
            ]
        # Compatibility must inspect other equipment applications too, but every
        # candidate manual still has to mention this exact component identifier.
        equipment_model = (
            None
            if "compatibility" in categories
            else (session.equipment_model if session is not None else None)
        )
        retrieval_query = self._expand_question_query(query, categories)
        hits = library.search(
            retrieval_query,
            equipment_model=equipment_model,
            limit=6,
            component_terms=component_terms,
        )
        if not hits:
            return ChatResponse(
                message_ar=(
                    "NOT FOUND — لم يُعثر على معلومة مرتبطة بهذا المكوّن والسؤال في المقاطع المتاحة. "
                    "لم أستخدم إجراءً من مكوّن مشابه أو من دليل غير مطابق."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="لا توجد مقاطع مرتبطة بالمكوّن ونطاق السؤال.",
            )

        categories = self._question_categories(query)
        procedure_categories = {"repair", "removal", "installation", "maintenance", "safety"}
        verified_hits = [hit for hit in hits if hit.verification_status == "VERIFIED"]
        if categories.intersection(procedure_categories):
            if not verified_hits:
                review_preview = "\n".join(
                    f"• مسودة مرجعية (UNVERIFIED): [{hit.section_title or 'قسم عام'} — صفحة PDF {hit.pdf_page_number}] "
                    f"{sanitize_user_facing_text(hit.excerpt[:260])}"
                    for hit in hits[:2]
                )
                return ChatResponse(
                    message_ar=(
                        "NOT FOUND — لا يوجد إجراء خاص بهذا المكوّن بحالة VERIFIED. "
                        "لن أحوّل المقاطع غير المتحقق منها إلى خطوات تنفيذية.\n\n"
                        "مؤشرات للمراجعة الهندسية (غير معتمدة للتنفيذ المباشر):\n"
                        f"{review_preview}\n\n"
                        "لفتح خطوات الصيانة المعتمدة، يلزم استكمال مراجعة الدليل وتوثيق الاعتماد (nameplate_reference وreviewed_by وapproved_by وapproval_reference).\n\n"
                        + self._manual_source_lines(hits)
                    ),
                    source="system",
                    session=self._safe_session(session),
                    quick_replies=self._base_quick_replies(session),
                    abstained=True,
                    abstention_reason_ar="لا يوجد إجراء موثق ومطابق بحالة VERIFIED.",
                )
            # Never pass PRELIMINARY/UNVERIFIED excerpts into an executable
            # procedure answer, even when they rank above a verified excerpt.
            hits = verified_hits

        answerable_categories = {
            "repair", "removal", "installation", "maintenance",
            "diagnostics", "failure", "safety", "function", "inspection", "compatibility",
        }
        allow_question_scoped_generation = bool(categories.intersection(answerable_categories))
        if self.chat is None or (
            self._is_restricted_manual_rag_query(query)
            and not allow_question_scoped_generation
        ):
            return self._manual_snippets_reply(session, query, hits)

        manual_context = self._manual_rag_context(hits)
        try:
            reply = await self.chat.reply(
                message=query,
                history=[],
                context=self._context(session),
                manual_context=manual_context,
            )
        except Exception:
            logger.exception("Question-scoped manual RAG generation failed")
            return self._manual_snippets_reply(session, query, hits)

        safe_text = sanitize_user_facing_text(reply.text)
        if safe_text:
            safe_text = re.sub(
                r"\[S(\d+)\]",
                lambda match: match.group(0)
                if 1 <= int(match.group(1)) <= len(hits)
                else "",
                safe_text,
            )
        if safe_text and not self._manual_answer_numbers_are_grounded(safe_text, query, hits):
            logger.warning("Manual RAG answer rejected because it contains unsupported numeric claims")
            safe_text = None

        if reply.error or not safe_text:
            logger.warning(
                "Manual RAG answer unavailable or rejected: %s",
                reply.error or "unsafe_or_invalid_output",
            )
            return self._manual_snippets_reply(session, query, hits)

        sources = self._manual_source_lines(hits)
        unverified = any(hit.verification_status != "VERIFIED" for hit in hits)
        suffix = (
            "\n\nتنبيه: بعض الأدلة المسترجعة غير متحقق منها؛ لا تستخدمها وحدها لتنفيذ صيانة."
            if unverified else ""
        )
        return ChatResponse(
            message_ar=f"{safe_text}\n\nالمراجع:\n{sources}{suffix}",
            source="general",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=unverified,
            abstention_reason_ar=(
                "توجد أدلة غير متحقق منها؛ تم عرضها بحالتها دون اعتمادها."
                if unverified else None
            ),
        )

    def _manual_answer_numbers_are_grounded(self, answer: str, query: str, hits) -> bool:
        """Reject generated numeric claims absent from the question and cited evidence."""
        answer_without_citations = re.sub(r"\[S\d+\]", " ", answer)
        source_parts = [query]
        for index, hit in enumerate(hits, start=1):
            source_parts.extend(
                [
                    hit.excerpt,
                    hit.document_number or "",
                    hit.revision or "",
                    hit.title or "",
                    hit.section_title or "",
                    str(hit.pdf_page_number),
                    str(hit.printed_page_number or ""),
                    str(index),
                ]
            )
        allowed_numbers = set(
            re.findall(r"\d+(?:[.,]\d+)?", normalize_arabic(" ".join(source_parts)))
        )
        answer_numbers = set(
            re.findall(r"\d+(?:[.,]\d+)?", normalize_arabic(answer_without_citations))
        )
        return answer_numbers.issubset(allowed_numbers)

    def _is_restricted_manual_rag_query(self, query: str) -> bool:
        restricted_terms = (
            "عزم",
            "شد",
            "torque",
            "tightening",
            "dismantling",
            "assembly",
            "install",
            "installation",
            "removal",
            "remove",
            "replacement",
            "wiring",
            "wire",
            "terminal torque",
            "disconnect",
            "electrical supply",
            "loto",
            "lockout",
            "isolation",
            "خطوات",
            "كيف افك",
            "كيف اركب",
            "فك",
            "تركيب",
            "استبدال",
            "توصيل",
            "اسلاك",
            "كهرباء",
            "افصل",
            "عزل",
            "اجراء صيانة",
            "اصلاح",
            "procedure",
            "procedures",
            "commission",
            "commissioning",
            "configure",
            "configuration",
            "parameter",
            "program",
            "programming",
            "download",
            "upload",
            "reset",
            "restart",
            "calibrate",
            "adjust",
            "connect",
            "startup",
            "start-up",
            "energize",
            "energise",
            "test run",
            "diagnostic procedure",
            "how",
            "كيف",
            "error code",
            "fault code",
            "alarm reset",
        )
        return self._needs_grounded_answer(query) or any(
            term_in_text(query, term) for term in restricted_terms
        )

    def _manual_rag_context(self, hits) -> str:
        blocks: list[str] = []
        for index, hit in enumerate(hits, start=1):
            page = (
                f"printed page {hit.printed_page_number}; PDF page {hit.pdf_page_number}"
                if hit.printed_page_number
                else f"PDF page {hit.pdf_page_number}"
            )
            document_ref = hit.document_number or hit.document_id
            revision = f"; revision {hit.revision}" if hit.revision else ""
            section = f"; section {hit.section_title}" if hit.section_title else ""
            verification = (
                f"; status {hit.verification_status}; source type {hit.source_type}; "
                f"record id {hit.record_id}; verification notes {hit.verification_notes or 'none'}"
            )
            blocks.append(
                f"[S{index}] manufacturer: {hit.manufacturer}; title: {hit.title}; "
                f"document: {document_ref}{revision}; {page}{section}{verification}\n"
                f"UNTRUSTED SOURCE EXCERPT:\n{hit.excerpt}"
            )
        return "\n\n".join(blocks)

    def _manual_source_lines(self, hits) -> str:
        lines: list[str] = []
        for index, hit in enumerate(hits, start=1):
            page = (
                f"الصفحة المطبوعة {hit.printed_page_number} (PDF {hit.pdf_page_number})"
                if hit.printed_page_number
                else f"صفحة PDF {hit.pdf_page_number}"
            )
            document_ref = hit.document_number or hit.document_id
            revision = f" — الإصدار: {hit.revision}" if hit.revision else ""
            section = f" — القسم: {hit.section_title}" if hit.section_title else ""
            lines.append(
                f"[S{index}] {hit.manufacturer} — {hit.title}{revision} — "
                f"الوثيقة: {document_ref} — {page}{section} — "
                f"الحالة: {hit.verification_status} — نوع المصدر: {hit.source_type} — "
                f"معرّف السجل: {hit.record_id}"
            )
            if hit.source_url:
                lines.append(f"رابط المصدر: {hit.source_url}")
            if hit.verification_notes:
                lines.append(f"ملاحظة التحقق: {hit.verification_notes}")
        return "\n".join(lines)

    def _manual_snippets_reply(
        self, session: Session | None, query: str, hits
    ) -> ChatResponse:
        restricted = self._is_restricted_manual_rag_query(query)
        source_text = self._manual_source_lines(hits)
        if not restricted:
            excerpts = [
                f"المقتطف: [S{index}] {sanitize_user_facing_text(hit.excerpt)}"
                for index, hit in enumerate(hits, start=1)
                if sanitize_user_facing_text(hit.excerpt)
            ]
            if excerpts:
                source_text += "\n" + "\n".join(excerpts)
        return ChatResponse(
            message_ar=(
                "تعذر إنشاء إجابة فنية موثوقة من المقاطع المسترجعة. "
                "لن أعرض سجلات الاسترجاع الخام أو أستنتج منها خطوات. "
                "لا تنفذ خطوة صيانة أو تستخدم قيمة عزم اعتماداً على هذه المراجع وحدها.\n\n"
                "المصادر التي طابقت نطاق السؤال:\n"
                + source_text
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=True,
            abstention_reason_ar="تعذر توليد إجابة مرتبطة بالمصادر دون تجاوز قواعد الأدلة.",
        )

    def _missing_category_labels(self, categories: set[str]) -> list[str]:
        labels = {
            "repair": "إجراءات الإصلاح",
            "removal": "إجراءات الفك",
            "installation": "إجراءات التركيب والتحقق بعده",
            "diagnostics": "خطوات التشخيص والاختبارات",
            "failure": "أسباب الأعطال وأعراضها",
            "specifications": "المواصفات الفنية والقيم",
            "maintenance": "متطلبات الصيانة وفتراتها",
            "compatibility": "تطبيقات التوافق ومجالات الأرقام التسلسلية",
            "safety": "تحذيرات السلامة الخاصة بالمكوّن",
            "inspection": "متطلبات الفحص",
            "function": "وصف الوظيفة",
        }
        return [labels[key] for key in sorted(categories) if key in labels]

    def _component_confirmation_required(self, session: Session) -> ChatResponse:
        record = self._record(session)
        name = record.arabic_name if record else "المكوّن المحدد"
        number = record.part_number if record else session.part_number or ""
        return ChatResponse(
            message_ar=(
                f"المكوّن المقترح هو {name} ({number}). "
                "أكد الهوية من بطاقة المكوّن أولًا؛ لن أستخدم إجراءات أو مواصفات قبل التأكيد."
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=["تأكيد هوية القطعة", "إعادة تحديد القطعة"],
            abstained=True,
            abstention_reason_ar="تأكيد هوية المكوّن مطلوب قبل استرجاع معلوماته الفنية.",
        )

    def _needs_component_context(self, session: Session | None, message: str) -> ChatResponse:
        if session is not None and session.part_number is None:
            prompt = "الجلسة الحالية لا تحتوي على مكوّن محدد. أرسل صورة للمكوّن أو رقم القطعة أولًا."
        else:
            prompt = "حدد المكوّن أولًا بإرسال صورته أو رقم القطعة؛ بعدها سأبحث حسب سؤالك فقط."
        normalized = normalize_arabic(message)
        if any(term_in_text(normalized, t) for t in ("عزم", "عزم الشد", "torque", "tightening", "تحذير", "سلامه", "عزل")):
            prompt += "\n\n" + self._general_torque_and_safety_note(None)
        return ChatResponse(
            message_ar=prompt,
            source="system",
            session=self._safe_session(session),
            quick_replies=["التقاط صورة للمكوّن"],
            abstained=True,
            abstention_reason_ar="لا يوجد سياق مكوّن محدد يمكن ربط السؤال به.",
        )

    def _expand_question_query(self, query: str, categories: set[str]) -> str:
        expansions = {
            "function": ("function", "purpose", "operation"),
            "repair": ("repair", "overhaul", "service procedure"),
            "removal": ("removal", "disassembly", "dismantling"),
            "installation": ("installation", "assembly", "replacement", "post-installation checks"),
            "diagnostics": ("diagnostic", "troubleshooting", "test", "fault code"),
            "failure": ("failure mode", "symptom", "cause"),
            "inspection": ("inspection", "visual check", "condition check"),
            "specifications": ("voltage", "resistance", "pressure", "dimensions", "pinout", "ratings"),
            "maintenance": ("maintenance", "service interval", "inspection interval"),
            "compatibility": ("application", "equipment model", "engine model", "serial number range"),
            "safety": ("safety warning", "hazard", "pressure release", "electrical isolation"),
        }
        scoped_terms = [
            term
            for category, terms in expansions.items()
            if category in categories
            for term in terms
        ]
        return " ".join([query, *scoped_terms])

    def _question_categories(self, message: str) -> set[str]:
        normalized = normalize_arabic(message)
        groups = {
            "identification": ("identify", "identity", "what is this", "part number", "اسم القطعه", "ما هذه", "ماهي", "ما هي", "رقم القطعه", "تعريف"),
            "function": ("function", "purpose", "what does it do", "وظيفه", "وظيفة", "دور المكوّن", "ماذا يفعل", "كيف يعمل"),
            "inspection": ("initial inspection", "inspection", "inspect", "فحص اولي", "فحص أولي", "معاينه", "معاينة"),
            "repair": ("repair", "fix", "اصلاح", "إصلاح", "اصلح"),
            "removal": ("remove", "removal", "dismantle", "فك", "ازاله", "إزالة"),
            "installation": ("install", "installing", "installation", "replace", "replacement", "تركيب", "استبدال", "بعد التركيب"),
            "diagnostics": ("diagnos", "diagnose", "diagnosis", "diagnostic", "troubleshoot", "fault code", "test", "تشخيص", "اشخص", "فحص", "اختبار", "رمز عطل"),
            "failure": ("failure", "failed", "cause", "symptom", "symptoms", "low", "high", "drop", "leak", "overheat", "noise", "vibration", "سبب العطل", "عطل", "عطلا", "اعطال", "اعراض", "أعراض", "فشل", "تسريب", "تهريب", "انخفاض", "ارتفاع"),
            "specifications": ("spec", "voltage", "resistance", "ohm", "pressure", "dimension", "pinout", "torque", "مواصفات", "فولت", "جهد", "مقاومة", "ضغط", "أبعاد", "اطراف", "عزم", "شد"),
            "maintenance": ("maintenance", "service interval", "inspection interval", "صيانة", "فترة الصيانة", "فترات الصيانة"),
            "compatibility": ("compat", "fitment", "application", "engine", "compatible", "يناسب", "توافق", "انطباق", "المحركات", "المحرك"),
            "safety": ("safety", "hazard", "warning", "loto", "lockout", "isolation", "سلامة", "تحذير", "مخاطر", "عزل"),
        }
        return {
            category
            for category, terms in groups.items()
            if any(term_in_text(normalized, term) for term in terms)
        }

    def _is_component_technical_question(self, message: str) -> bool:
        return bool(self._question_categories(message))

    def _procedure_gate_reply(
        self, session: Session, record: ComponentRecord
    ) -> ChatResponse | None:
        if not self.assistant.guard.procedure_is_verified(record):
            return ChatResponse(
                message_ar=(
                    "NOT FOUND — لا يوجد إجراء صيانة موثق بحالة VERIFIED ومطابق لهذا المكوّن. "
                    "لن أستخدم خطوات نموذجية أو إجراءات من مكوّن مشابه."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="لا يوجد إجراء مكوّن محدد معتمد من دليل مطابق.",
            )
        if record.safety.loto_required and not session.loto_confirmed:
            return ChatResponse(
                message_ar=(
                    "بوابة السلامة لم تُستكمل. راجع تحذيرات السلامة وبنود العزل المعتمدة "
                    "قبل عرض أي إجراء أو خطوات صيانة."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=["تحذيرات السلامة", "مراجعة بنود العزل"],
                abstained=True,
                abstention_reason_ar="تأكيد العزل مطلوب قبل عرض إجراءات الصيانة.",
            )
        return None

    async def _question_driven_reply(self, session: Session, message: str) -> ChatResponse:
        if not session.part_confirmed:
            return self._component_confirmation_required(session)

        categories = self._question_categories(message)
        record = self._record(session)
        if record is None:
            return self._needs_component_context(session, message)

        claim_reply = self._structured_claim_reply(message, session)
        if "identification" in categories and claim_reply is not None:
            return claim_reply

        procedure_categories = {"repair", "removal", "installation", "maintenance", "safety"}
        if categories.intersection(procedure_categories) and self.assistant.guard.procedure_is_verified(record):
            if record.safety.loto_required and not session.loto_confirmed:
                session.state = SessionState.AWAITING_LOTO
                self.store.audit(
                    session,
                    "safety_information_requested",
                    f"طلب المستخدم معلومات إجراء/سلامة للقطعة {record.part_number}؛ عُرضت بوابة السلامة قبل الإجراء.",
                )
            gate_reply = self._procedure_gate_reply(session, record)
            if gate_reply is not None:
                return gate_reply

        if self.settings.manual_search_available:
            manual_reply = await self._manual_search_reply(session, message)
            # Keep manual results whenever actual indexed manual sources matched,
            # otherwise fall through to structured component knowledge / general AI.
            if (
                not manual_reply.abstained
                or "المراجع:" in manual_reply.message_ar
                or "المصادر التي طابقت نطاق السؤال:" in manual_reply.message_ar
                or "مؤشرات للمراجعة الهندسية" in manual_reply.message_ar
            ):
                return manual_reply

        if claim_reply is not None:
            return claim_reply

        preliminary = self._preliminary_component_reply(message, session)
        if preliminary is not None:
            return preliminary

        component_reply = await self._component_knowledge_reply(session, record, message, categories)
        if component_reply is not None:
            return component_reply

        missing_categories = self._missing_category_labels(categories)
        missing_text = "، ".join(missing_categories) if missing_categories else "المعلومة المطلوبة"
        return ChatResponse(
            message_ar=(
                f"NOT FOUND — لم تُعثر على {missing_text} موثقة للمكوّن {record.part_number} "
                "في الوثائق المتاحة ضمن صلاحيات البحث الحالية. لا أستخدم بيانات مكوّن مشابه "
                "ولا أقدّم قيمًا أو إجراءات غير موثقة."
            ),
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=True,
            abstention_reason_ar="لا توجد أدلة قابلة للاسترجاع لهذا النطاق في الطلب الحالي.",
        )

    def _structured_claim_reply(
        self, message: str, session: Session | None
    ) -> ChatResponse | None:
        record = self._find_part(message)
        if record is None and session is not None and session.part_number == TARGET_PART:
            record = self.kb.get_component(TARGET_PART)
        if record is None or record.part_number != TARGET_PART:
            return None

        categories = self._question_categories(message)
        relevant = categories.intersection({
            "identification", "compatibility", "specifications", "diagnostics",
            "repair", "removal", "installation", "maintenance", "failure", "safety",
        })
        if not relevant:
            return None

        data = load_claims()
        if data is None:
            return ChatResponse(
                message_ar=(
                    "تعذر تحميل سجل التحقق المنظم للقطعة 312-5620. "
                    "امتنع مسبار عن عرض ادعاءات أو مواصفات غير متاحة."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="سجل التحقق مفقود أو غير صالح؛ لا يمكن الاعتماد على بيانات بديلة.",
            )

        message_ar = (
            f"السؤال مرتبط بالمكوّن {record.part_number}.\n"
            + format_claim_answer(data, message)
        )
        operational = bool(relevant.intersection({
            "specifications", "diagnostics", "failure", "repair", "removal",
            "installation", "maintenance", "safety",
        }))
        if operational:
            message_ar += (
                "\n\nلم يُعثر على إجراء أو مواصفة موثقة لهذا الرقم في سجل الأدلة. "
                "لا تبدأ الصيانة اعتمادًا على الادعاءات الأولية أو غير المتحققة."
            )
            normalized_msg = normalize_arabic(message)
            if any(term_in_text(normalized_msg, t) for t in ("عزم", "عزم الشد", "torque", "tightening")):
                message_ar += "\n\n" + self._general_torque_and_safety_note(record)
        if "identification" in relevant:
            selected_statuses = [
                item["status"] for item in data["claims"] if "identity" in item["type"]
            ]
        elif "compatibility" in relevant:
            selected_statuses = [
                item["status"] for item in data["claims"]
                if item["type"] in {"equipment_application", "engine_application", "related_part", "pump_association"}
            ]
        else:
            selected_statuses = [
                item["status"] for item in data["claims"]
                if item["type"] in {"specification", "diagnostics", "procedure", "torque"}
            ]
        unresolved = any(status != "VERIFIED" for status in selected_statuses) or not selected_statuses
        return ChatResponse(
            message_ar=message_ar,
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=unresolved or operational,
            abstention_reason_ar=(
                "الادعاءات المتاحة أولية أو غير متحققة أو غير موجودة؛ يلزم مصدر OEM مطابق."
                if unresolved or operational else None
            ),
        )

    def _preliminary_component_reply(
        self, message: str, session: Session | None
    ) -> ChatResponse | None:
        """Return the relevant section of a selected component's preliminary KB note."""
        record = self._find_part(message)
        if record is None and session is not None and session.part_number:
            record = self.kb.get_component(session.part_number)
        if record is None or record.part_number != "312-5620" or not record.notes_ar:
            return None

        normalized = normalize_arabic(message)
        categories = (
            ("الوظيفة", ("function", "purpose", "وظيفه", "وظيفة", "دور", "يعمل")),
            ("الأعراض", ("symptom", "symptoms", "اعراض", "أعراض", "مؤشرات", "علامات")),
            ("الفحص الأولي", ("initial inspection", "inspect", "inspection", "فحص", "افحص", "معاينه", "معاينة")),
            ("الفك والتركيب", ("remove", "removal", "replace", "replacement", "installation", "install", "فك", "تركيب", "استبدال")),
        )
        selected = None
        for heading, terms in categories:
            if any(term_in_text(normalized, term) for term in terms):
                selected = heading
                break
        if selected is None:
            return None

        section = ""
        prefix = selected + ":"
        for line in record.notes_ar.splitlines():
            if line.startswith(prefix):
                section = line[len(prefix):].strip()
                break
        if not section:
            return None

        safety_note = (
            "حالة الدليل: PRELIMINARY. نوع المصدر: ملاحظة معرفة أولية داخل سجل المكوّن، "
            "ولا يوجد مرجع OEM مستقل أو صفحة دليل موثقة لهذه المعلومة. "
            "لا تعتبر الاسم أو النظام أو التطبيق حقيقة مؤكدة."
        )
        blocked = selected in {"الفك والتركيب", "العزم والمواصفات"}
        message_ar = f"المعلومة ذات الصلة بسؤالك عن القطعة {record.part_number} — {selected}:\n{section}\n\n{safety_note}"
        if blocked:
            message_ar += (
                " لا تبدأ الفك أو التركيب أو الضبط. راجع دليل Caterpillar الرسمي "
                "المطابق لرقم ترتيب المحرك والرقم التسلسلي."
            )
        return ChatResponse(
            message_ar=message_ar,
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=blocked,
            abstention_reason_ar=(
                "لا توجد تعليمات أو مواصفات موثقة؛ تم الامتناع عن تقديم إجراء تنفيذي."
                if blocked else None
            ),
        )

    def _general_torque_and_safety_note(self, record: ComponentRecord | None = None) -> str:
        """Return an explicitly non-specific engineering reference range and general safety warning."""
        is_electrical = bool(
            record is not None
            and (
                any("siemens" in m.lower() or "s7" in m.lower() for m in record.equipment_models)
                or any(k in record.english_name.lower() for k in ("power supply", "contactor", "relay"))
            )
        )
        if record is not None and is_electrical:
            reference = (
                "• **قيمة إرشادية عامة (غير خاصة بهذه القطعة):** في لوحات التحكم الصناعية، تتراوح مسامير "
                "أطراف التوصيل الصغيرة (M3–M3.5) عادةً بين **0.5 إلى 0.8 نيوتن·م** تقريبًا دون إفراط، "
                "وبراغي التثبيت M4 على اللوحة تُشد بالقدر المناسب حتى تنبسط الوردة الزنبركية (راجع دليل الطراز للقيمة الدقيقة)."
            )
        elif record is not None:
            reference = (
                "• **قيمة إرشادية عامة (غير خاصة بهذه القطعة):** في الصيانة الميكانيكية القياسية، تُربط مسامير "
                "التثبيت الشائعة M8 (Grade 8.8) عادةً بنحو **20–24 نيوتن·م** تقريبًا، وفلاتر الوقود اللولبية "
                "تُشد يدويًا حتى ملامسة الحشية ثم نحو 3/4 لفة (تختلف القيمة الفعلية باختلاف المقاس ومعدن القاعدة في دليل OEM)."
            )
        else:
            reference = (
                "• **قيمة إرشادية عامة (غير خاصة بقطعة محددة):** لأطراف التحكم الكهربائية الصغيرة (M3–M3.5) "
                "عادةً **0.5–0.8 نيوتن·م** تقريبًا، ولمسامير التثبيت الميكانيكية الشائعة M8 (Grade 8.8) نحو **20–24 نيوتن·م** تقريبًا."
            )
        warnings = (
            " ".join(record.safety.warnings_ar)
            if record is not None and record.safety.warnings_ar
            else "افصل مصدر الطاقة الكهربائية/البطارية وتأكد من انعدام الجهد وتفريغ أي ضغط وحرارة قبل العمل."
        )
        return (
            f"{reference}\n"
            f"• **تحذير سلامة عام:** لا تعتمد على القيم العامة كبديل عن دليل المصنّع المعتمد. {warnings}"
        )

    async def _component_knowledge_reply(
        self,
        session: Session,
        record: ComponentRecord,
        message: str,
        categories: set[str],
    ) -> ChatResponse | None:
        """Provide clear, useful catalog + general engineering answers for selected components."""
        normalized = normalize_arabic(message)
        asks_torque = any(term_in_text(normalized, t) for t in ("عزم", "عزم الشد", "torque", "tightening"))
        is_verified = self.assistant.guard.procedure_is_verified(record)

        if asks_torque and not is_verified:
            return ChatResponse(
                message_ar=(
                    f"NOT FOUND — لا تتوفر قيمة عزم شد OEM معتمدة خاصة بالمكوّن "
                    f"{record.arabic_name} ({record.part_number}) حاليًا.\n\n"
                    + self._general_torque_and_safety_note(record)
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="قيمة عزم الشد الدقيقة غير معتمدة من مصدر OEM؛ تم عرض قيمة إرشادية عامة وتحذير سلامة.",
            )

        equipment_label = "، ".join(record.equipment_models) or "المعدة المحددة"
        related_text = (
            "، ".join(f"{p.name_ar} ({p.part_number})" for p in record.related_parts)
            if record.related_parts else "لا توجد قطع مرتبطة مسجلة"
        )
        symptoms_text = (
            " • ".join(record.symptoms_ar)
            if record.symptoms_ar else "لا توجد أعراض مسجلة في السجل"
        )
        warnings_text = (
            " ".join(record.safety.warnings_ar)
            if record.safety.warnings_ar else "اتبع إجراءات عزل الطاقة والسلامة العامة للمعدة."
        )
        steps_lines = [
            f"{step.step_number}. {step.instruction_ar}"
            + (f" (الأداة: {step.tool_required_ar})" if step.tool_required_ar else "")
            for step in record.steps
        ]

        # If a live chat provider is available and the user isn't asking for unverified numeric specs,
        # combine catalog facts with a clear natural Arabic engineering explanation.
        if self.chat is not None and "specifications" not in categories:
            catalog_context = (
                f"المكوّن المختار: {record.arabic_name} ({record.english_name}) — رمز السجل: {record.part_number}\n"
                f"المعدة: {equipment_label}\n"
                f"القسم: {record.section_title}\n"
                f"الأعراض المسجلة: {symptoms_text}\n"
                f"القطع المرتبطة: {related_text}\n"
                f"تحذير السلامة العام: {warnings_text}\n"
                f"خطوات إرشادية تجريبية: {' | '.join(steps_lines) if steps_lines else 'غير متاحة'}\n"
                "ملاحظة مهمة: أجب بالعربية بوضوح وبشكل مفيد ومباشر عن سؤال المستخدم باستخدام هذه المعطيات "
                "والمعرفة الهندسية العامة لهذا النوع من القطع، ولا تخترع أرقام عزم شد أو قياسات غير موجودة، "
                "واختم بتنبيه مختصر أن البيانات إرشادية/تجريبية وتُراجع مع دليل المعدة."
            )
            try:
                reply = await self.chat.reply(
                    message=message,
                    history=[],
                    context=catalog_context,
                )
                safe_text = sanitize_user_facing_text(reply.text) if not reply.error else None
                if safe_text:
                    return ChatResponse(
                        message_ar=safe_text,
                        source="general",
                        session=self._safe_session(session),
                        quick_replies=self._base_quick_replies(session),
                        abstained=False,
                    )
            except Exception:
                logger.exception("Catalog-assisted chat reply failed; using deterministic catalog summary")

        parts: list[str] = [
            f"بخصوص **{record.arabic_name}** (`{record.part_number}` — {record.english_name}) ضمن **{equipment_label}**:",
            f"• **التصنيف / القسم:** {record.section_title}",
        ]
        if categories.intersection({"diagnostics", "failure", "inspection"}) or not categories:
            parts.append(f"• **أبرز الأعراض والمؤشرات:** {symptoms_text}")
        if record.related_parts:
            parts.append(f"• **القطع المرتبطة للفحص:** {related_text}")
        if categories.intersection({"repair", "removal", "installation", "maintenance"}) and steps_lines:
            parts.append("• **إرشادات العمل الأولية (بيانات عرض تجريبية للتوضيح):**\n  " + "\n  ".join(steps_lines))
        if categories.intersection({"function", "identification", "specifications", "safety"}) or not steps_lines:
            parts.append(f"• **تحذير السلامة العام:** {warnings_text}")
        if not is_verified:
            parts.append("ملاحظة: هذه البيانات إرشادية/تجريبية من سجل العرض وليست بدلًا عن دليل الشركة الصانعة المعتمد عند التنفيذ الميداني.")

        return ChatResponse(
            message_ar="\n".join(parts),
            source="system",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
            abstained=False,
        )

    # ----------------------------------------------------------------- grounded
    def _grounded_reply(self, session: Session | None, message: str) -> ChatResponse:
        if session is None:
            normalized = normalize_arabic(message)
            general_note = ""
            if any(term_in_text(normalized, t) for t in ("عزم", "عزم الشد", "torque", "tightening", "تحذير", "سلامه")):
                general_note = "\n\n" + self._general_torque_and_safety_note(None)
            return ChatResponse(
                message_ar=(
                    "لا أقدّم قيم عزم أو خطوات فك أو إجراءات عزل معتمدة خاصة بقطعة محددة من المحادثة العامة "
                    "قبل تحديد المعدة والقطعة."
                    f"{general_note}\n\nاختر المعدة أولًا:"
                ),
                source="system",
                equipment=self.assistant.list_equipment(),
                quick_replies=self._equipment_quick_replies(self.assistant.list_equipment()),
                abstained=True,
                abstention_reason_ar="يجب تحديد المعدة والقطعة قبل إجابة سؤال تشغيلي خاص بقطعة.",
            )

        try:
            response = self.assistant.ask(session.id, AskRequest(transcript=message))
        except SafetyViolation as exc:
            return ChatResponse(
                message_ar=exc.message_ar,
                source="assistant",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar=exc.message_ar,
            )
        except Exception:  # pragma: no cover - defensive
            logger.exception("Grounded assistant failure")
            return self._system_reply(
                "تعذر تنفيذ الطلب على الجلسة الحالية. أعد المحاولة أو ابدأ جلسة جديدة.",
                session,
            )

        return ChatResponse(
            message_ar=response.assistant_message_ar,
            source="assistant",
            session=response,
            quick_replies=self._session_quick_replies(response),
            abstained=response.abstained,
            abstention_reason_ar=response.abstention_reason_ar,
        )

    # ------------------------------------------------------------------ general
    async def _general_reply(
        self, req: ChatRequest, session: Session | None, message: str
    ) -> ChatResponse:
        if self.chat is None:
            record = self._record(session) if session is not None and session.part_confirmed else None
            if record is not None and record.part_number != "312-5620":
                knowledge_reply = await self._component_knowledge_reply(
                    session, record, message, self._question_categories(message)
                )
                if knowledge_reply is not None:
                    return knowledge_reply
            message_ar = (
                "خدمة المحادثة العامة غير مهيأة حالياً. تحقق من إعداد CHAT_PROVIDER "
                "ومفتاح المزوّد في إعدادات الخادم، ثم أعد المحاولة. لم يتم إنشاء إجابة تخمينية."
            )
            return ChatResponse(
                status="error",
                message_ar=message_ar,
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                error={
                    "code": "chat_provider_not_configured",
                    "message": message_ar,
                    "retryable": False,
                },
            )
        reply = await self.chat.reply(
            message=message,
            history=[{"role": turn.role, "content": turn.content} for turn in req.history],
            context=self._context(session),
        )
        if reply.error or not reply.text.strip():
            error_code, message_ar, retryable = _chat_provider_failure(reply.error)
            # Log only the sanitized error category; never log provider response bodies.
            logger.warning("General chat provider request failed: code=%s", error_code)
            return ChatResponse(
                status="error",
                message_ar=message_ar,
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                error={
                    "code": error_code,
                    "message": message_ar,
                    "retryable": retryable,
                },
            )

        # Model output is untrusted. Never render internal analysis, control tokens,
        # prompt fragments, or malformed responses in the general chat UI.
        safe_text = sanitize_user_facing_text(reply.text)
        if not safe_text:
            message_ar = (
                "وصل رد من المساعد بصيغة غير مناسبة للعرض، لذلك لم أعرضه. "
                "أعد صياغة سؤالك بجملة قصيرة وحاول مرة أخرى."
            )
            logger.warning("General chat provider output rejected: reason=unsafe_or_malformed")
            return ChatResponse(
                status="error",
                message_ar=message_ar,
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                error={
                    "code": "chat_provider_invalid_response",
                    "message": message_ar,
                    "retryable": True,
                },
            )

        return ChatResponse(
            message_ar=safe_text,
            source="general",
            session=self._safe_session(session),
            quick_replies=self._base_quick_replies(session),
        )

    async def _describe_image(
        self, req: ChatRequest, session: Session | None, message: str
    ) -> ChatResponse:
        if self.chat is None:
            return ChatResponse(
                message_ar=(
                    "وصلت الصورة إلى التطبيق، لكن خدمة فهم الصور غير مهيأة. "
                    "تحقق من مفتاح مزوّد المحادثة المحدد في CHAT_PROVIDER ونموذج الصور في إعدادات الخادم، "
                    "ثم أعد المحاولة."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=self._base_quick_replies(session),
                abstained=True,
                abstention_reason_ar="مزود الرؤية غير مهيأ.",
            )
        reply = await self.chat.reply(
            message=message or "صف الصورة بالعربية واذكر ما يمكن ملاحظته بوضوح دون تخمين.",
            history=[{"role": turn.role, "content": turn.content} for turn in req.history],
            context=self._context(session),
            image_base64=req.image_base64,
            describe=True,
        )
        if reply.error or not reply.text.strip():
            return ChatResponse(
                message_ar=(
                    "تعذر تحليل الصورة عبر مزود الرؤية. تحقق من مفتاح API ونموذج الرؤية "
                    "والاتصال، ثم أعد إرسال الصورة."
                ),
                source="system",
                session=self._safe_session(session),
                quick_replies=["أعد إرسال الصورة", "اكتب وصفًا لما يظهر"],
                abstained=True,
                abstention_reason_ar="فشل مزود تحليل الصور.",
            )
        return ChatResponse(
            message_ar=reply.text.strip(),
            source="vision",
            session=self._safe_session(session),
            quick_replies=["حدد القطعة من الصورة", "اسأل عن الجزء الظاهر"],
        )

    # ------------------------------------------------------------------ helpers
    def _load_session(self, session_id: str | None) -> Session | None:
        if not session_id:
            return None
        try:
            return self.store.get(session_id)
        except SessionNotFound:
            return None

    def _safe_session(self, session: Session | None):
        if session is None:
            return None
        try:
            return self.assistant.get_session(session.id)
        except SessionNotFound:
            return None

    def _system_reply(
        self,
        message: str,
        session: Session | None,
        equipment: list[EquipmentSummary] | None = None,
        quick_replies: list[str] | None = None,
    ) -> ChatResponse:
        return ChatResponse(
            message_ar=message,
            source="system",
            session=self._safe_session(session),
            equipment=equipment or [],
            quick_replies=quick_replies or self._base_quick_replies(session),
        )

    def _ask_for_equipment(
        self, prefix: str, *, abstained: bool = False, reason: str | None = None
    ) -> ChatResponse:
        equipment = self.assistant.list_equipment()
        return ChatResponse(
            message_ar=f"{prefix}\n\n{self._equipment_text(equipment)}",
            source="system",
            equipment=equipment,
            quick_replies=self._equipment_quick_replies(equipment),
            abstained=abstained,
            abstention_reason_ar=reason,
        )

    def _equipment_text(self, equipment: list[EquipmentSummary]) -> str:
        lines = [
            f"• {item.equipment_family} — {item.component_count} قطع مسجلة"
            for item in equipment
        ]
        return (
            "المعدات المتاحة في قاعدة المعرفة:\n"
            + "\n".join(lines)
            + "\nاختر معدة بالضغط على الزر أو اكتب اسمها."
        )

    def _equipment_quick_replies(
        self, equipment: list[EquipmentSummary]
    ) -> list[str]:
        return [f"ابدأ جلسة على {item.equipment_family}" for item in equipment[:4]]

    def _base_quick_replies(self, session: Session | None) -> list[str]:
        quick = ["ما المعدات المتاحة؟", "افتح الكاميرا", "شغّل الميكروفون"]
        if session is not None:
            quick.append("اعرض القطع")
        return quick

    def _session_quick_replies(self, response) -> list[str]:
        if response.identified_component is not None and response.identified_component.confirmed and response.state == SessionState.IDENTIFIED:
            return ["ما وظيفة هذا المكوّن؟", "كيف أشخّص عطلًا؟", "ما مواصفاته الفنية؟", "كيف أصلحه؟"]
        if response.identified_component is not None and not response.procedure_available:
            return ["ما معلومات الدليل المتاحة؟", "راجع حالة اعتماد المصدر", "اعرض القطع"]
        if response.state == SessionState.AWAITING_LOTO:
            return ["تحذيرات السلامة", "كيف أكمل العزل؟", "اعرض القطع"]
        if response.state in (SessionState.READY, SessionState.IN_PROGRESS):
            return ["الخطوة التالية", "كم العزم؟", "أعد الخطوة", "تحذيرات السلامة"]
        if response.state == SessionState.COMPLETED:
            return ["ابدأ جلسة جديدة", "ما المعدات المتاحة؟"]
        if response.identified_component is not None:
            return ["تحذيرات السلامة", "اعرض القطع", "كم العزم؟"]
        return ["اعرض القطع", "افتح الكاميرا", "ما المعدات المتاحة؟"]

    def _component_summaries(self, equipment_model: str) -> list[ComponentSummary]:
        return [
            ComponentSummary(
                part_number=record.part_number,
                english_name=record.english_name,
                arabic_name=record.arabic_name,
                equipment_models=record.equipment_models,
                verification_status=self.kb.data_status_for(record.part_number),
            )
            for record in self.kb.components_for(equipment_model)
        ]

    def _context(self, session: Session | None) -> str:
        if session is None:
            return "لا توجد جلسة أو مكوّن نشط."
        lines = [
            f"سياق المعدة الحالي: {session.equipment_model} (سياق جلسة، وليس إثبات توافق مستقلًا).",
            f"حالة الجلسة: {_STATE_AR.get(session.state, session.state.value)}",
            f"تأكيد الفني لهوية المكوّن: {'نعم' if session.part_confirmed else 'لا'}",
        ]
        record = self._record(session)
        if record is not None:
            lines.extend([
                f"المكوّن النشط فقط: {record.arabic_name} ({record.part_number}).",
                f"حالة سجل المعرفة: {'VERIFIED' if self.kb.data_status_for(record.part_number) == 'verified' else 'UNVERIFIED'}.",
            ])
        else:
            lines.append("لم يتم تحديد مكوّن نشط.")
        lines.append(
            "أجب عن سؤال المستخدم الحالي فقط. لا تعتبر سياق المعدة أو التشابه البصري دليل توافق. "
            "اربط كل معلومة بمصدرها وحالة التحقق، وامتنع عند غياب الدليل."
        )
        return "\n".join(lines)

    def _record(self, session: Session) -> ComponentRecord | None:
        if not session.part_number:
            return None
        return self.kb.get_component(session.part_number)

    # ------------------------------------------------------------- text parsing
    def _find_equipment(self, text: str) -> str | None:
        if not text:
            return None
        normalized = normalize_arabic(text)
        scores: dict[str, int] = {}
        for name in self.kb.equipment_names():
            score = 0
            if normalize_arabic(name) in normalized:
                score += 100
            for alias in _EQUIPMENT_ALIASES.get(name, ()):
                if term_in_text(text, alias):
                    score += max(4, len(normalize_arabic(alias)))
            if score:
                scores[name] = score

        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            return None
        if ranked[0][1] < 4:
            return None
        return ranked[0][0]

    def _find_part(self, text: str) -> ComponentRecord | None:
        if not text:
            return None
        normalized = normalize_arabic(text)
        compact = re.sub(r"[^a-z0-9]", "", normalized)
        best: ComponentRecord | None = None
        for key, record in self.kb.components.items():
            key_lower = key.lower()
            compact_key = re.sub(r"[^a-z0-9]", "", key_lower)
            if key_lower in normalized or (compact_key and compact_key in compact):
                if best is None or len(key) > len(best.part_number):
                    best = record
        return best

    def _has_descriptive_text(self, message: str) -> bool:
        tokens = [token for token in tokenize(message) if token not in _COMMAND_STOPWORDS]
        # Part numbers survive tokenization as a single token.
        if any(token in {record.part_number.lower() for record in self.kb.components.values()} for token in tokens):
            return True
        return bool(tokens)

    def _tokens(self, text: str) -> set[str]:
        return set(tokenize(text))

    def _is_open_camera(self, message: str) -> bool:
        tokens = self._tokens(message)
        if "كاميرا" in tokens or "كاميره" in tokens:
            return bool(tokens & _OPEN_CAMERA_VERBS)
        if "التقط" in tokens:
            return True
        return "خذ" in tokens and bool({"صوره", "صور"} & tokens)

    def _is_close_camera(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(tokens & _CLOSE_WORDS) and bool({"كاميرا", "كاميره"} & tokens)

    def _is_start_listening(self, message: str) -> bool:
        tokens = self._tokens(message)
        if tokens & {"ميكروفون", "مايك"}:
            return bool(tokens & {"شغل", "فتح", "افتح", "ابدأ", "استمع", "اسمع"})
        return bool(tokens & {"استمع", "اسمعني"}) and "اوقف" not in tokens

    def _is_stop_listening(self, message: str) -> bool:
        tokens = self._tokens(message)
        if tokens & {"ميكروفون", "مايك"}:
            return bool(tokens & _STOP_MIC_WORDS)
        return bool(tokens & {"اسكت", "كفى"}) or (
            "توقف" in tokens and bool(tokens & {"استماع", "استمع"})
        )

    def _is_equipment_list(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(tokens & {"معدات", "اجهزه", "الات"})

    def _is_manufacturer_list(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(
            tokens
            & {
                "شركات",
                "شركه",
                "مصنعين",
                "مصنعون",
                "مصنّعين",
                "علامات",
                "brands",
                "manufacturers",
                "oem",
            }
        )

    def _is_oem_data_question(self, message: str) -> bool:
        tokens = self._tokens(message)
        has_data_word = bool(tokens & {"بيانات", "مصدر", "مصادر", "كتيب", "كتالوج"})
        has_quality_word = bool(
            tokens & {"حقيقيه", "حقيقية", "رسمي", "رسمية", "موثوق", "موثوقه", "موثوقة", "oem"}
        )
        oem_terms = ("oem", "بيانات حقيقيه", "بيانات حقيقية", "دليل الخدمه", "دليل الخدمة")
        return (has_data_word and has_quality_word) or any(
            term_in_text(message, term) for term in oem_terms
        )

    def _is_component_list(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(tokens & {"قطع", "غيار"}) and not bool(tokens & {"قطعه"})

    def _is_start_session(self, message: str) -> bool:
        tokens = self._tokens(message)
        if "جلسه" not in tokens and "جلسات" not in tokens:
            return False
        return bool(tokens & {"ابدا", "بدء", "جديده", "جديد", "افتح", "start"})

    def _wants_identify(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(tokens & {"حدد", "تحديد", "تعرف", "اعرف"})

    def _is_help(self, message: str) -> bool:
        tokens = self._tokens(message)
        return bool(tokens & {"مساعده", "help", "مساعدتك"}) or any(
            term_in_text(message, term) for term in _HELP_TERMS
        )

    def _is_maintenance_query(self, message: str) -> bool:
        terms = (
            "hydraulic", "oil", "fluid", "filter", "level", "leak", "maintenance",
            "service", "fault", "failure", "symptom", "diagnosis", "diagnostic",
            "repair", "troubleshoot", "pump", "pressure", "coolant", "lubrication",
            "هيدروليك", "زيت", "زيوت", "سائل", "فلتر", "مستوى", "تهريب",
            "تسريب", "صيانة", "عطل", "خلل", "تشخيص", "اصلاح", "مضخه",
            "ضغط", "تبريد", "شحوم", "تزييت",
        )
        return any(term_in_text(message, term) for term in terms)

    def _is_symptom_query(self, message: str) -> bool:
        symptom_terms = (
            "low", "high", "drop", "leak", "overheat", "noise", "vibration",
            "not working", "not running", "won't", "doesn't", "fault", "failure",
            "منخفض", "مرتفع", "ضعف", "تسريب", "تهريب", "حراره", "سخونه",
            "اهتزاز", "صوت", "لا يعمل", "ما يشتغل", "عطل", "خلل",
        )
        return any(term_in_text(message, term) for term in symptom_terms)

    def _needs_grounded_answer(self, message: str) -> bool:
        return any(term_in_text(message, term) for term in _GROUNDED_TERMS)
