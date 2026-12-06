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

export async function loadMeetups(): Promise<MeetupIndex> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  const index: MeetupIndex = new Map();
  try {
    const res = await fetch("/api/meetups", { signal: ctrl.signal });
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
