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
export type AiChunk = { chunk_id: string; kind: "meta" | "detail" | "image"; content: string };
export type AiDropped = { text: string; reason: string };
export type AiTrace = {
  conditions: Partial<AiConditions>;
  candidates: number;
  retrieved: { chunk_id: string; score: number }[];
  prompt_version: string;
  model: string | null;
  tokens: { prompt_tokens: number; completion_tokens: number };
  timings_ms: { parse: number; filter: number; embed: number; search: number; generate: number; verify: number };
  reason: string | null;
  cache_hit: boolean;
  parse_error?: string;
  masked?: number;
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

// 발표용 우선 토큰: 서버가 남겨 둔 AI 사용량(AI_DAILY_RESERVE)을 발표자 노트북만 쓸 수 있게 한다.
// 주소 끝에 '#priority=값'을 붙여 한 번 열면 이 브라우저에 저장되고 주소에서는 바로 지운다
// (# 뒤는 서버로 가지 않고, 화면에 비친 주소에도 남지 않는다).
const PRIORITY_KEY = "gachi.aiPriority";
export function capturePriorityToken() {
  const m = location.hash.match(/(?:^#|&)priority=([^&]*)/);
  if (!m) return;
  const value = decodeURIComponent(m[1]);
  if (value) localStorage.setItem(PRIORITY_KEY, value);
  else localStorage.removeItem(PRIORITY_KEY);
  history.replaceState(null, "", location.pathname + location.search);
}
function priorityHeader(): Record<string, string> {
  const token = localStorage.getItem(PRIORITY_KEY);
  return token ? { "x-ai-priority": token } : {};
}

// AI가 실패해 규칙 기반 결과로 바꿔 보여 줄 때, 이용자가 이유를 알 수 있게 한 줄로 알려 준다.
export function fallbackNote(error: unknown): string {
  const code = error instanceof AiError ? error.code : "";
  if (code === "daily_budget") return "오늘 AI 사용량을 다 써서 · 기본 검색 결과로 보여 드려요 (한국 시각 오후 5시쯤 다시 돼요)";
  if (code === "rate_limit") return "AI 요청이 몰려서 · 기본 검색 결과로 보여 드려요 (1분 뒤 다시 시도해 보세요)";
  if (code === "timeout") return "AI 응답이 늦어져서 · 기본 검색 결과로 보여 드려요";
  if (code === "offline") return "AI 서버에 연결하지 못해서 · 기본 검색 결과로 보여 드려요";
  return "AI 연결 안 됨 · 규칙 기반 결과";
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 25000);
  try {
    const response = await fetch(`${API_BASE}/ai/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...priorityHeader() },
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

// GET /activities/{id}의 상세 설명. 목록에는 포함되지 않는다.
export type ActivityDetailResponse = {
  activity: Activity;
  detail: {
    detail_text: string | null;
    detail_source: string | null;
    text_hash: string | null;
    intro_images: string[];
    detail_checked_at: string | null;
    image_text: string | null;
    image_text_model: string | null;
  } | null;
};

export async function getActivityDetail(id: number, signal: AbortSignal): Promise<ActivityDetailResponse> {
  const response = await fetch(`${API_BASE}/activities/${id}`, { signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export const aiParse = (text: string) => post<AiParseResponse>("parse", { text });
export const aiAsk = (question: string, includeEnded = false) => post<AiAskResponse>("ask", { question, include_ended: includeEnded });
export const aiDraft = (activityId: number, tone: Tone) => post<AiDraftResponse>("draft", { activity_id: activityId, tone });

// 취향어 의미 순위: 화면이 이미 조건으로 거른 후보(ids) 안에서 취향어와 의미가 가까운 순서
export type RankScore = { activity_id: number; score: number; kind: string; snippet: string };
export type AiRankResponse = { terms: string[]; scores: RankScore[]; cache_hit: boolean };
export const aiRank = (terms: string[], ids: number[]) => post<AiRankResponse>("rank", { terms, ids: ids.slice(0, 2000) });
export const aiFeedback = (logId: number, vote: "up" | "down", reason?: string) =>
  post<{ ok: boolean }>("feedback", { log_id: logId, score: vote === "up" ? 1 : -1, ...(reason !== undefined ? { reason } : {}) });

// ── 운영 지표 (발표자 보기) ─────────────────────────────────

async function getJson<T>(path: string, timeoutMs = 20000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE}${path}`, { signal: controller.signal });
    const body = await response.json().catch(() => null);
    // /health/deep은 DB가 끊기면 503과 함께 원인을 보낸다. 그 내용도 화면에 보여 준다.
    if (!response.ok && !(response.status === 503 && body)) throw new Error(`HTTP ${response.status}`);
    return body as T;
  } finally {
    clearTimeout(timer);
  }
}

export type Usage = {
  used: number;
  budget: number;
  reserve: number;
  public_limit: number;
  remaining_public: number;
  remaining_total: number;
  resets_at: string;
  resets_in_s: number;
  estimated: boolean;
};

export type Freshness = {
  last_collect_at: string | null;
  last_collect_ok: boolean | null;
  last_collect_errors: number | null;
  age_hours: number | null;
  stale_after_hours: number;
  stale: boolean;
  activities: number;
  ongoing: number;
  ongoing_by_source: Record<string, number>;
};

export type DeepHealth = {
  checked_at: string;
  status: "ok" | "degraded" | "down";
  db: { ok: boolean; latency_ms?: number; error?: string };
  data?: Freshness;
  ai?: { configured: boolean; embed_configured: boolean; fallback_configured: boolean; cache_size: number; usage_today: Usage | null };
  warnings: string[];
};

export type Latency = { count: number; p50: number | null; p95: number | null };
export type Summary = {
  requests: number;
  ok: number;
  protected: number;
  success_rate: number | null;
  cache_hit_rate: number | null;
  fallback_rate: number | null;
  errors: Record<string, number>;
  latency_ms: Record<string, Latency>;
  avg_tokens: { prompt: number | null; completion: number | null };
  grounded_rate: number | null;
  feedback: { up: number; down: number };
};
export type Slo = { name: string; value: number | null; target: number | null; unit: "ms" | "ratio" | "calls"; lower_is_better: boolean; met: boolean | null };
export type Metrics = {
  as_of: string;
  days: number;
  overall: Summary;
  daily: (Summary & { date: string })[];
  ask_latency_histogram: { from_s: number; to_s: number | null; count: number }[];
  usage_today: Usage;
  blocked_by_rate_limit_since_start: number;
  slo: Slo[];
  recent_errors: { at: string; endpoint: string; code: string }[];
};

export const getDeepHealth = () => getJson<DeepHealth>("/health/deep");
export const getMetrics = (days: number) => getJson<Metrics>(`/ai/metrics?days=${days}`);
