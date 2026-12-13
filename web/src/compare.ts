// 후보 비교의 '승자 배지'. AI 없이 이미 가진 칸(가격·러닝타임·관람연령·열린 모임·기간)만으로 계산한다.
// 값이 하나뿐이거나 모두 같으면 배지를 주지 않는다 (비교할 거리가 없으니까).
import type { Activity } from "./types";
import type { MeetupIndex } from "./meetups";
import { deadline, minCost } from "./filters";

export type WinKey = "cheap" | "short" | "kid" | "meet";
export const WIN_LABEL: Record<WinKey, string> = {
  cheap: "💰 가장 저렴",
  short: "⏱ 가장 짧음",
  kid: "👶 아이랑 OK",
  meet: "🔥 모임 제일 많음",
};

const KID_MONTHS = 84; // 만 7세 이하도 볼 수 있으면 '아이랑 OK'

// 가장 작은(또는 큰) 값을 가진 행사들. 값이 2개 이상이고 모두 같지 않을 때만
function best(list: Activity[], value: (a: Activity) => number | null, pick: "min" | "max"): Set<number> {
  const known = list.map((a) => [a.activity_id, value(a)] as const).filter((x): x is readonly [number, number] => x[1] !== null);
  if (known.length < 2) return new Set();
  const vals = known.map((x) => x[1]);
  const target = pick === "min" ? Math.min(...vals) : Math.max(...vals);
  if (vals.every((v) => v === target)) return new Set();
  return new Set(known.filter((x) => x[1] === target).map((x) => x[0]));
}

export type Verdict = {
  wins: Map<number, WinKey[]>;
  summary: string | null;
};

export function compare(list: Activity[], meetups: MeetupIndex): Verdict {
  const sets: Record<WinKey, Set<number>> = {
    cheap: best(list, minCost, "min"),
    short: best(list, (a) => a.runtime_min || null, "min"),
    kid: (() => {
      const ok = list.filter((a) => a.min_age_months !== null && a.min_age_months !== undefined && a.min_age_months <= KID_MONTHS);
      return ok.length > 0 && ok.length < list.length ? new Set(ok.map((a) => a.activity_id)) : new Set<number>();
    })(),
    meet: best(list, (a) => (meetups.get(a.activity_id)?.length ?? 0) || null, "max"),
  };
  // 모임이 하나뿐인 경우(다른 후보는 0개)도 '제일 많음'으로 본다
  if (!sets.meet.size) {
    const has = list.filter((a) => (meetups.get(a.activity_id)?.length ?? 0) > 0);
    if (has.length === 1 && list.length > 1) sets.meet = new Set([has[0].activity_id]);
  }
  const wins = new Map<number, WinKey[]>();
  for (const a of list) {
    const w = (Object.keys(sets) as WinKey[]).filter((k) => sets[k].has(a.activity_id));
    wins.set(a.activity_id, w);
  }
  return { wins, summary: summarize(list, wins) };
}

function summarize(list: Activity[], wins: Map<number, WinKey[]>): string | null {
  if (list.length < 2) return null;
  const ranked = [...list].sort((x, y) => (wins.get(y.activity_id)?.length ?? 0) - (wins.get(x.activity_id)?.length ?? 0));
  const top = wins.get(ranked[0].activity_id)?.length ?? 0;
  const second = wins.get(ranked[1].activity_id)?.length ?? 0;
  const urgent = list.find((a) => deadline(a)?.level === "hot");
  const tail = urgent ? ` 단, ‘${urgent.title}’은(는) ${deadline(urgent)!.text}이라 서둘러야 해요.` : "";
  if (top === 0) return `비교할 만한 차이가 크지 않아요. 끌리는 걸로 골라도 좋아요.${tail}`;
  if (top === second) return `막상막하예요! 항목마다 앞서는 후보가 달라요.${tail}`;
  return `‘${ranked[0].title}’이(가) ${top}개 항목에서 앞서요.${tail}`;
}
