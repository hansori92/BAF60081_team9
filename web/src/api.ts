import type { Activity, City, DatePreset } from "./types";
import type { MeetupDraft, Tone } from "./ai";
import type { ErrorKind } from "./components";

export type AiConditions = {
  city: City | null;
  region: string | null;
  activity_type: "공연" | "축제" | "전시" | "러닝" | null;
  date_preset: DatePreset | "nextweekend" | null;
  date_from: string | null;
  date_to: string | null;
  max_cost: number | null;
  free_only: boolean;
  age_months: number | null;
  max_runtime: number | null;
  unsupported_preferences: string[];
};

export type AiMeta = {
  provider: string;
  model: string;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  fallback_used: boolean;
  retried: boolean;
  cache_hit: boolean;
  prompt_version: string;
};

export type AiParseResponse = {
  conditions: AiConditions;
  confidence: number;
  recognized: number;
  server_fixes: string[];
  log_id: number | null;
  meta: AiMeta;
};

export type AiActivity = Activity & {
  lat: number | null;
  min_age_months: number | null;
  runtime_min: number | null;
  external_id: string | null;
  lng: number | null;
  created_at: string;
};
export type AiChunk = { chunk_id: string; kind: string; content: string };
export type AiDropped = { text: string; reason: string };
export type AiTrace = {
  conditions: AiConditions;
  candidates: number;
  retrieved: { chunk_id: string; score: number }[];
  prompt_version: string;
  model: string;
  tokens: { prompt_tokens: number; completion_tokens: number };
  timings_ms: { parse: number; filter: number; embed: number; search: number; generate: number; verify: number };
  reason: string | null;
  cache_hit: boolean;
  parse_error?: string;
};
export type AiAskResponse = {
  sentences: { text: string; refs: number[] }[];
  sources: { activity: AiActivity; score: number; chunks: AiChunk[] }[];
  noEvidence: boolean;
  parsed: Pick<AiParseResponse, "conditions" | "confidence">;
  dropped: AiDropped[];
  trace: Partial<AiTrace>;
  log_id: number | null;
};
export type AiDraftResponse = {
  draft: MeetupDraft;
  ai_fields: (keyof MeetupDraft)[];
  warnings: string[];
  log_id: number | null;
  meta: AiMeta;
};

export class AiError extends Error {
  constructor(public kind: ErrorKind | "offline", public code: string, message: string) {
    super(message);
    this.name = "AiError";
  }
}

const API_BASE = (import.meta.env.VITE_API_BASE || "/api").replace(/\/+$/, "");

async function post<T>(path: string, body: unknown): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 25000);
  try {
    const response = await fetch(`${API_BASE}/ai/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    const payload = await response.json().catch((error: unknown) => {
      if (controller.signal.aborted) throw new AiError("server_down", "timeout", "AI 응답 시간이 초과됐어요.");
      if (!(error instanceof SyntaxError)) throw error;
      if (response.ok) throw new AiError("server_down", "bad_output", "AI 응답 형식을 확인할 수 없어요.");
      return null;
    });
    if (!response.ok) {
      const detail = payload?.detail;
      const code = typeof detail?.code === "string" ? detail.code : `http_${response.status}`;
      const message = typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : `AI 요청에 실패했어요 (${response.status}).`;
      const kind = response.status === 429 || code === "rate_limit" ? "rate_limit" : "server_down";
      throw new AiError(kind, code, message);
    }
    return payload as T;
  } catch (error) {
    if (error instanceof AiError) throw error;
    if (controller.signal.aborted) throw new AiError("server_down", "timeout", "AI 응답 시간이 초과됐어요.");
    throw new AiError("offline", "offline", "AI 서버에 연결할 수 없어요.");
  } finally {
    clearTimeout(timer);
  }
}

export const aiParse = (text: string) => post<AiParseResponse>("parse", { text });
export const aiAsk = (question: string, includeEnded = false) => post<AiAskResponse>("ask", { question, include_ended: includeEnded });
export const aiDraft = (activityId: number, tone: Tone) => post<AiDraftResponse>("draft", { activity_id: activityId, tone });
export const aiFeedback = (logId: number, vote: "up" | "down", reason?: string) =>
  post<{ ok: boolean }>("feedback", { log_id: logId, score: vote === "up" ? 1 : -1, ...(reason !== undefined ? { reason } : {}) });
