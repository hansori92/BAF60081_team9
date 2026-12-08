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

export type Me = { user_id: number; nickname: string };
const ME_KEY = "gachi.me";

export function getMe(): Me | null {
  try {
    const v = JSON.parse(localStorage.getItem(ME_KEY) || "null");
    return v && typeof v.user_id === "number" && typeof v.nickname === "string" ? v : null;
  } catch {
    return null;
  }
}

export function saveMe(me: Me | null) {
  try {
    if (me) localStorage.setItem(ME_KEY, JSON.stringify({ user_id: me.user_id, nickname: me.nickname }));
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
      headers: { "Content-Type": "application/json" },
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
