// 행사마다 열린 모임 수·참여 인원 (백엔드 GET /meetups, 최근 50개).
// 이미 지난 모임은 세지 않는다. 서버가 답하지 않으면 빈 목록으로 두고 화면에 아무것도 표시하지 않는다.
import { createContext, useContext } from "react";

export type Meetup = {
  meetup_id: number;
  activity_id: number;
  name: string;
  meet_at: string | null;
  capacity: number;
  place_name: string | null;
  participant_count: number;
};

export type MeetupIndex = Map<number, Meetup[]>;

export const MeetupContext = createContext<MeetupIndex>(new Map());

export function useMeetups(activityId: number): Meetup[] {
  return useContext(MeetupContext).get(activityId) ?? [];
}

const TIMEOUT_MS = 15000;
const API_BASE = (import.meta.env.VITE_API_BASE || "/api").replace(/\/+$/, "");

export async function loadMeetups(): Promise<MeetupIndex> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  const index: MeetupIndex = new Map();
  try {
    const res = await fetch(`${API_BASE}/meetups`, { signal: ctrl.signal });
    if (!res.ok) return index;
    const list = (await res.json()) as Meetup[];
    if (!Array.isArray(list)) return index;
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    for (const m of list) {
      if (m.meet_at && new Date(m.meet_at) < today) continue;
      index.set(m.activity_id, [...(index.get(m.activity_id) ?? []), m]);
    }
    return index;
  } catch {
    return index;
  } finally {
    clearTimeout(timer);
  }
}

// "12.13(토) 14:00"
export function fmtMeetAt(s: string | null) {
  if (!s) return "시간 미정";
  const d = new Date(s);
  const dow = "일월화수목금토"[d.getDay()];
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getMonth() + 1}.${d.getDate()}(${dow}) ${hh}:${mm}`;
}

// ── 모임 저장 (모임 초안 → POST /users, POST /meetups) ─────────────────
// 모임을 만들려면 모임장(host_id)이 필요하다. 처음 한 번 닉네임으로 이용자를 만들고 이 브라우저에 기억해 둔다.

// token: 합류할 때 서버가 한 번 주는 본인 확인 열쇠. 글쓰기·참여·나가기 요청에 X-User-Token으로 보낸다.
// (열쇠가 생기기 전에 만든 예전 이용자는 token이 없고, 서버도 그대로 받아 준다)
export type Me = { user_id: number; nickname: string; token?: string };
const ME_KEY = "gachi.me";

export function getMe(): Me | null {
  try {
    const v = JSON.parse(localStorage.getItem(ME_KEY) || "null");
    if (!v || typeof v.user_id !== "number" || typeof v.nickname !== "string") return null;
    return { user_id: v.user_id, nickname: v.nickname, ...(typeof v.token === "string" ? { token: v.token } : {}) };
  } catch {
    return null;
  }
}

function authHeaders(): Record<string, string> {
  const token = getMe()?.token;
  return token ? { "X-User-Token": token } : {};
}

export function saveMe(me: Me | null) {
  try {
    if (me) localStorage.setItem(ME_KEY, JSON.stringify({ user_id: me.user_id, nickname: me.nickname, ...(me.token ? { token: me.token } : {}) }));
    else localStorage.removeItem(ME_KEY);
  } catch {
    // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등)는 이번 접속 동안만 기억한다
  }
}

export type NewMeetup = {
  activity_id: number;
  host_id: number;
  name: string;
  meet_at: string | null; // "2026-12-13T14:00" (한국 시각, 시간대 표시 없이)
  capacity: number;
  place_name: string | null;
  how: string | null;
};
export type CreatedMeetup = Meetup & { host_id: number; how: string | null };

export class SaveError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = "SaveError";
  }
}

// 서버 오류 문구: 직접 쓴 안내(문자열)는 그대로, 입력 검사(422)는 첫 항목의 문구만 보여 준다
function detailMessage(detail: unknown, status: number): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") return detail[0].msg.replace(/^Value error, /, "");
  return `저장하지 못했어요 (${status}). 잠시 뒤 다시 시도해 주세요.`;
}

async function send<T>(path: string, body: unknown): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 30000); // 서버가 잠들어 있으면 깨는 데 30초 가까이 걸린다
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    const payload = await res.json().catch(() => null);
    if (!res.ok) throw new SaveError(res.status, detailMessage(payload?.detail, res.status));
    return payload as T;
  } catch (error) {
    if (error instanceof SaveError) throw error;
    throw new SaveError(0, "서버에 연결하지 못했어요. 잠시 뒤 다시 눌러 주세요. (서버가 잠들어 있으면 30초쯤 걸려요)");
  } finally {
    clearTimeout(timer);
  }
}

export const createUser = (nickname: string) => send<Me>("/users", { nickname });
export const createMeetup = (meetup: NewMeetup) => send<CreatedMeetup>("/meetups", meetup);

// ── 모임방 (참여·나가기·참여자·모임톡) ─────────────────────────────────
// 백엔드에 이미 있는 API를 쓴다: GET·POST /meetups/{id}/participants, DELETE /meetups/{id}/participants/{user_id},
// GET·POST /meetups/{id}/messages. 메시지는 참여한 사람만 쓸 수 있다 (서버가 403으로 막는다).

export type MeetupFull = CreatedMeetup & { gender_filter: string | null; age_filter: string | null };
export type Member = { user_id: number; nickname: string | null; age_group: string | null; gender: string | null; joined_at: string };
export type Talk = { message_id: number; user_id: number; nickname: string | null; body: string; created_at: string };

async function request<T>(method: "GET" | "DELETE", path: string, timeoutMs = 15000, headers?: Record<string, string>): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    // GET에는 보통 열쇠를 붙이지 않는다 (필요 없는 곳에 붙이면 사전 확인 요청이 한 번 더 간다). 필요한 GET은 headers로 넘긴다
    const res = await fetch(`${API_BASE}${path}`, { method, signal: ctrl.signal, headers: headers ?? (method === "GET" ? undefined : authHeaders()) });
    const payload = await res.json().catch(() => null);
    if (!res.ok) throw new SaveError(res.status, typeof payload?.detail === "string" ? payload.detail : `요청이 실패했어요 (${res.status}). 잠시 뒤 다시 시도해 주세요.`);
    return payload as T;
  } catch (error) {
    if (error instanceof SaveError) throw error;
    throw new SaveError(0, "서버에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요. (서버가 잠들어 있으면 30초쯤 걸려요)");
  } finally {
    clearTimeout(timer);
  }
}

// 모임 하나를 따로 주는 API가 없어서, 최근 모임 50개 안에서 찾는다
export async function getMeetup(id: number): Promise<MeetupFull | null> {
  const list = await request<MeetupFull[]>("GET", "/meetups", 30000);
  return (Array.isArray(list) ? list : []).find((m) => m.meetup_id === id) ?? null;
}
export const listMembers = (id: number) => request<Member[]>("GET", `/meetups/${id}/participants`, 30000);
export const listTalks = (id: number) => request<Talk[]>("GET", `/meetups/${id}/messages`, 30000);
export const joinMeetup = (id: number, userId: number) => send<Member>(`/meetups/${id}/participants`, { user_id: userId });
// 본인이면 '나가기', 모임장이 다른 사람을 지정하면 '내보내기' (내보낸 사람은 다시 못 들어온다)
export const leaveMeetup = (id: number, userId: number) => request<{ ok: boolean; kicked?: boolean }>("DELETE", `/meetups/${id}/participants/${userId}`);
export const sendTalk = (id: number, userId: number, body: string) => send<Talk>(`/meetups/${id}/messages`, { user_id: userId, body });

// 열쇠의 주인 (다른 기기로 옮길 때 코드 확인), 내가 들어간 모임 (모임장 포함)
export const whoAmI = (token: string) => request<Me>("GET", "/users/me", 30000, { "X-User-Token": token });
export const myMeetups = () => request<MeetupFull[]>("GET", "/users/me/meetups", 30000, authHeaders());

// 참여자 표시: "닉네임 · 30대(여)" (연령대·성별이 없으면 닉네임만)
export function memberLabel(m: Pick<Member, "nickname" | "age_group" | "gender">) {
  const age = m.age_group && m.age_group !== "선택 안 함" ? m.age_group : "";
  const g = m.gender && m.gender !== "선택 안 함" ? m.gender : "";
  const tail = age && g ? `${age}(${g})` : age || g;
  return `${m.nickname ?? "이름 없음"}${tail ? ` · ${tail}` : ""}`;
}

// 끝난 모임: 만나는 시각에서 3시간이 지났으면 끝난 것으로 본다 (시간 미정이면 끝나지 않음)
export function isEnded(meetAt: string | null, now = Date.now()) {
  return Boolean(meetAt && now > new Date(meetAt).getTime() + 3 * 3600 * 1000);
}

// 모임방 주소 (초대 링크). 이 주소를 받은 사람은 바로 그 모임방으로 들어온다
export function roomUrl(id: number) {
  return `${location.origin}${location.pathname}#room-${id}`;
}

// ── 내 모임 목록: 내가 만들거나 들어간 모임을 이 브라우저에 기억한다 (서버에 '내 모임' API가 없음) ──
export type MyRoom = { meetup_id: number; name: string; activity_id: number; meet_at: string | null };
const ROOMS_KEY = "gachi.rooms";

export function getMyRooms(): MyRoom[] {
  try {
    const v = JSON.parse(localStorage.getItem(ROOMS_KEY) || "[]");
    return Array.isArray(v) ? v.filter((r) => typeof r?.meetup_id === "number") : [];
  } catch {
    return [];
  }
}

function writeRooms(list: MyRoom[]) {
  try {
    localStorage.setItem(ROOMS_KEY, JSON.stringify(list.slice(0, 30)));
  } catch {
    // 저장소를 못 쓰면 목록만 기억하지 못한다 (모임 참여 자체는 서버에 남는다)
  }
}

export function rememberRoom(m: Pick<MeetupFull, "meetup_id" | "name" | "activity_id" | "meet_at">) {
  const room: MyRoom = { meetup_id: m.meetup_id, name: m.name, activity_id: m.activity_id, meet_at: m.meet_at };
  writeRooms([room, ...getMyRooms().filter((r) => r.meetup_id !== m.meetup_id)]);
}

export function forgetRoom(id: number) {
  writeRooms(getMyRooms().filter((r) => r.meetup_id !== id));
}

// ── 안 읽은 메시지: 모임마다 마지막으로 본 메시지 번호를 이 브라우저에 기억한다 ──
const SEEN_KEY = "gachi.seen";

function readSeen(): Record<string, number> {
  try {
    const v = JSON.parse(localStorage.getItem(SEEN_KEY) || "{}");
    return v && typeof v === "object" ? v : {};
  } catch {
    return {};
  }
}

export function getSeen(id: number): number {
  return readSeen()[id] ?? 0;
}

export function markSeen(id: number, messageId: number) {
  const seen = readSeen();
  if ((seen[id] ?? 0) >= messageId) return;
  seen[id] = messageId;
  try {
    localStorage.setItem(SEEN_KEY, JSON.stringify(seen));
  } catch {
    // 저장소를 못 쓰면 안 읽은 수만 정확하지 않다
  }
}

// ── 다른 기기로 옮기기 코드: 번호·닉네임·열쇠를 한 줄 글자로 ──
// 이 코드를 가진 사람은 내 이름으로 글을 쓸 수 있으므로, 내 기기끼리만 옮긴다 (화면에서 안내한다)
const CODE_PREFIX = "GACHI-";

export function makeMoveCode(me: Me): string | null {
  if (!me.token) return null;
  const json = JSON.stringify({ u: me.user_id, n: me.nickname, t: me.token });
  const b64 = btoa(String.fromCharCode(...new TextEncoder().encode(json)));
  return CODE_PREFIX + b64.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function readMoveCode(code: string): Me | null {
  const raw = code.trim().replace(/\s+/g, "");
  if (!raw.startsWith(CODE_PREFIX)) return null;
  try {
    let b64 = raw.slice(CODE_PREFIX.length).replace(/-/g, "+").replace(/_/g, "/");
    while (b64.length % 4) b64 += "=";
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const v = JSON.parse(new TextDecoder().decode(bytes));
    return typeof v?.u === "number" && typeof v?.n === "string" && typeof v?.t === "string" ? { user_id: v.u, nickname: v.n, token: v.t } : null;
  } catch {
    return null;
  }
}
