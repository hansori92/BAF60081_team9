import { useMemo } from "react";
import type { Activity } from "../types";
import { applyConditions } from "../filters";
import { ActivityCard } from "../components";

export const CATS = ["공연", "전시", "축제"];

// 첫 화면 위 한 줄: "12월 6일 토요일 · 이번 주말 행사 214건"
export function todayLine(items: Activity[], loading = false) {
  const d = new Date();
  const dow = "일월화수목금토"[d.getDay()];
  if (loading) return `${d.getMonth() + 1}월 ${d.getDate()}일 ${dow}요일 · 이번 주말 행사 불러오는 중…`;
  const n = applyConditions(items, { date: "weekend" }).length;
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${dow}요일 · 이번 주말 행사 ${n.toLocaleString("ko-KR")}건`;
}

type Props = {
  items: Activity[];
  onOpen: (a: Activity) => void;
  onDraft: (a: Activity) => void;
  onMore: (type: string) => void;
  onManual: () => void;
};

// 검색 전 첫 화면 아래: 유형별로 이번 주말(없으면 이번 주, 그래도 없으면 지금) 행사 4개씩
export default function Browse({ items, onOpen, onDraft, onMore, onManual }: Props) {
  const rows = useMemo(
    () =>
      CATS.map((t) => {
        let when = "이번 주말";
        let list = applyConditions(items, { type: t, date: "weekend" });
        if (list.length < 4) {
          when = "이번 주";
          list = applyConditions(items, { type: t, date: "thisweek" });
        }
        if (list.length < 4) {
          when = "지금 볼 수 있는";
          list = applyConditions(items, { type: t });
        }
        // 포스터 있는 행사를 앞으로 (그 안의 순서는 그대로)
        const shown = [...list].sort((x, y) => Number(Boolean(y.image_url)) - Number(Boolean(x.image_url))).slice(0, 4);
        return { t, when, shown, total: applyConditions(items, { type: t }).length };
      }).filter((r) => r.shown.length > 0),
    [items],
  );

  return (
    <section className="browse" aria-label="이번 주 둘러보기">
      {rows.map((r) => (
        <div key={r.t} className="browse-row">
          <div className="browse-head">
            <h2>
              {r.when} <em>{r.t}</em>
            </h2>
            <button className="more-link" onClick={() => onMore(r.t)}>
              {r.t} 전체 {r.total}건 →
            </button>
          </div>
          <div className="grid">
            {r.shown.map((a) => (
              <ActivityCard key={a.activity_id} a={a} onOpen={onOpen} onDraft={onDraft} />
            ))}
          </div>
        </div>
      ))}
      <p className="browse-foot">
        지금 볼 수 있는 활동 <b>{applyConditions(items, {}).length}건</b> · 출처 KOPIS · 한국관광공사 · 한국문화정보원.{" "}
        <button className="link" onClick={onManual}>
          AI 없이 조건 직접 고르기
        </button>
      </p>
    </section>
  );
}

// 서버가 깨어나는 동안: 둘러보기 줄 모양만 먼저 그린다 (화면 전체를 멈추지 않는다)
export function BrowseSkeleton() {
  return (
    <section className="browse" aria-busy="true">
      <p className="boot-line" role="status">
        <span className="spinner sm" /> 공공 데이터 불러오는 중… 서버가 잠들어 있으면 최대 15초 걸려요. 그동안 검색어를 먼저 적어 두셔도 돼요.
      </p>
      {CATS.map((t) => (
        <div key={t} className="browse-row">
          <div className="browse-head">
            <h2>
              이번 주말 <em>{t}</em>
            </h2>
          </div>
          <div className="skeletons">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="skel-card">
                <div className="skeleton skel-thumb" />
                <div className="skel-body">
                  <div className="skeleton skel-tag" />
                  <div className="skeleton skel-title" />
                  <div className="skeleton skel-meta" />
                </div>
              </div>
            ))}
          </div>
        </div>
      ))}
    </section>
  );
}
