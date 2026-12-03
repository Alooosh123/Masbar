import type {
  AssistantResponse,
  AuditEntry,
  ChatRequest,
  ChatResponse,
  ComponentSummary,
  EquipmentSummary,
  HealthResponse,
  AuthMeResponse,
  AuthUser,
  ConversationSummary,
  ConversationDetail,
  VoiceTranscribeResponse,
} from "../types";

function inferApiUrl(): string {
  const configured = import.meta.env.VITE_API_URL as string | undefined;
  if (configured && configured.trim()) return configured.trim().replace(/\/$/, "");

  if (typeof window !== "undefined") {
    // Vite development server runs separately from the local API.
    if (import.meta.env.DEV && window.location.hostname) {
      return `http://${window.location.hostname}:8010`;
    }

    // Production frontend proxies /api, /health and /ws to the private backend.
    return window.location.origin;
  }

  return "http://localhost:8010";
}

export const API_URL = inferApiUrl();

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function request<T>(
  path: string,
  init?: RequestInit,
  timeoutMs = 60_000
): Promise<T> {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_URL}${path}`, {
      credentials: "include",
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
      ...init,
      signal: controller.signal,
    });

    // Keep the timeout active until the response body is consumed. A server that
    // sends headers but stalls while streaming JSON must not leave the UI loading.
    const payload = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = payload?.detail;
      const fallbackMessage =
        response.status === 504
          ? "انتهت مهلة انتظار مزوّد تحليل الصور على الخادم. التقط صورة أصغر أو أعد المحاولة بعد قليل."
          : response.status === 502 || response.status === 503
            ? "الخدمة غير متاحة مؤقتًا على الخادم. أعد المحاولة بعد لحظات."
            : "حدث خطأ غير متوقع في الخادم.";
      const message =
        typeof detail === "string"
          ? detail
          : detail?.message_ar || fallbackMessage;
      throw new ApiError(message, response.status, detail?.code);
    }
    return payload as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError(
        "انتهت مهلة الاتصال بالخادم. تحقق من الخدمة ثم أعد المحاولة.",
        408,
        "request_timeout"
      );
    }
    throw new ApiError(
      "تعذر الاتصال بالخادم. تحقق من تشغيل الخادم الخلفي واتصال الواجهة به.",
      0,
      "network_error"
    );
  } finally {
    window.clearTimeout(timeoutId);
  }
}

export interface IdentifyPayload {
  part_number?: string;
  transcript?: string;
  image_base64?: string;
  visual_confidence?: number;
  bounding_box?: [number, number, number, number];
}

export const api = {
  health: () => request<HealthResponse>("/health", undefined, 12_000),

  me: () => request<AuthMeResponse>("/api/v1/auth/me", undefined, 12_000),

  login: (email: string, password: string) =>
    request<{ authenticated: boolean; user: AuthUser }>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),

  logout: () => request<{ authenticated: boolean }>("/api/v1/auth/logout", { method: "POST" }),

  customers: () => request<{ customers: AuthUser[] }>("/api/v1/auth/users/customers"),

  createCustomer: (email: string, displayName: string) =>
    request<{ user: AuthUser; temporary_password: string; must_change_password: boolean }>(
      "/api/v1/auth/users/customers",
      { method: "POST", body: JSON.stringify({ email, display_name: displayName }) }
    ),

  updateCustomer: (id: string, payload: { email?: string; display_name?: string }) =>
    request<{ user: AuthUser }>(`/api/v1/auth/users/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  setCustomerActive: (id: string, isActive: boolean) =>
    request<{ user: AuthUser }>(`/api/v1/auth/users/${encodeURIComponent(id)}/activation`, {
      method: "POST",
      body: JSON.stringify({ is_active: isActive }),
    }),

  resetCustomerPassword: (id: string) =>
    request<{ user: AuthUser; temporary_password: string; must_change_password: boolean }>(
      `/api/v1/auth/users/${encodeURIComponent(id)}/reset-password`,
      { method: "POST" }
    ),

  changePassword: (currentPassword: string, newPassword: string) =>
    request<{ changed: boolean; user: AuthUser }>("/api/v1/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),

  conversations: () =>
    request<{ conversations: ConversationSummary[] }>("/api/v1/conversations"),

  getConversation: (id: string) =>
    request<ConversationDetail>(`/api/v1/conversations/${encodeURIComponent(id)}`),

  deleteConversation: (id: string) =>
    request<{ deleted: boolean; conversation_id: string }>(
      `/api/v1/conversations/${encodeURIComponent(id)}`,
      { method: "DELETE" }
    ),

  chat: (payload: ChatRequest) =>
    request<ChatResponse>("/api/v1/chat", {
      method: "POST",
      body: JSON.stringify(payload),
    }, 100_000),

  transcribeVoice: async (
    audioBlob: Blob,
    filename = "recording.webm",
    language = "ar"
  ): Promise<VoiceTranscribeResponse> => {
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 45_000);
    const form = new FormData();
    form.append("file", audioBlob, filename);
    form.append("language", language);

    try {
      const response = await fetch(`${API_URL}/api/v1/voice/transcribe`, {
        method: "POST",
        credentials: "include",
        body: form,
        signal: controller.signal,
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok) {
        const detail = payload?.detail;
        const message =
          typeof detail === "string"
            ? detail
            : detail?.message_ar || "تعذر تحويل التسجيل الصوتي إلى نص.";
        throw new ApiError(message, response.status, detail?.code);
      }
      return payload as VoiceTranscribeResponse;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (error instanceof DOMException && error.name === "AbortError") {
        throw new ApiError(
          "انتهت مهلة تحويل الصوت على الخادم. حاول بتسجيل أقصر.",
          408,
          "request_timeout"
        );
      }
      throw new ApiError(
        "تعذر إرسال التسجيل الصوتي إلى الخادم.",
        0,
        "network_error"
      );
    } finally {
      window.clearTimeout(timeoutId);
    }
  },

  equipment: () => request<EquipmentSummary[]>("/api/v1/equipment"),

  components: (q?: string, equipment?: string) => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (equipment) params.set("equipment", equipment);
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return request<ComponentSummary[]>(`/api/v1/components${suffix}`);
  },

  createSession: (equipmentModel: string) =>
    request<AssistantResponse>("/api/v1/sessions", {
      method: "POST",
      body: JSON.stringify({ equipment_model: equipmentModel }),
    }),

  getSession: (sessionId: string) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}`),

  identify: (sessionId: string, payload: IdentifyPayload) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}/identify`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  confirmPart: (sessionId: string) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}/confirm`, { method: "POST" }),

  confirmLoto: (sessionId: string, confirmedItemIds: string[], note?: string) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}/loto`, {
      method: "POST",
      body: JSON.stringify({
        confirmed_item_ids: confirmedItemIds,
        technician_note: note || null,
      }),
    }),

  step: (sessionId: string, action: "next" | "prev" | "repeat" | "goto", stepIndex?: number) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}/step`, {
      method: "POST",
      body: JSON.stringify({ action, step_index: stepIndex ?? null }),
    }),

  ask: (sessionId: string, transcript: string) =>
    request<AssistantResponse>(`/api/v1/sessions/${sessionId}/ask`, {
      method: "POST",
      body: JSON.stringify({ transcript }),
    }),

  audit: (sessionId: string) =>
    request<{ session_id: string; state: string; entries: AuditEntry[] }>(
      `/api/v1/sessions/${sessionId}/audit`
    ),
};
