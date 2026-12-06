import { useEffect, useMemo, useState } from "react";
import type { Activity, Pref } from "./types";
import { SOURCE_LABEL, applyConditions, fmtAge, fmtCost, fmtPeriod, fmtRuntime } from "./filters";
import { PREF_LABEL, evidenceFor } from "./prefs";

type Shape = React.CSSProperties;

// 포스터가 없을 때 쓰는 그림 세 가지 (행사 번호로 고른다. 내용과는 관계없는 장식)
const POSTCARDS: { bg: string; shapes: Shape[] }[] = [
  {
    bg: "var(--blue)",
    shapes: [
      { left: "18%", top: "14%", width: "38%", height: "72%", background: "#fff", opacity: 0.12 },
      { right: "14%", bottom: "16%", width: 56, height: 56, borderRadius: "50%", background: "#fff" },
    ],
  },
  {
    bg: "var(--soft)",
    shapes: [
      { left: 0, top: 0, bottom: 0, width: "34%", background: "var(--red)" },
      { right: "16%", top: "22%", width: 70, height: 70, background: "var(--ink)" },
    ],
  },
  {
    bg: "var(--ink)",
    shapes: [
      { left: "14%", bottom: 0, width: "44%", height: "58%", borderRadius: "999px 999px 0 0", background: "var(--blue)" },
      { right: "12%", top: "18%", width: 40, height: 40, borderRadius: "50%", background: "var(--red)" },
    ],
  },
];

function Postcard({ seed }: { seed: number }) {
  const p = POSTCARDS[seed % POSTCARDS.length];
  return (
    <div className="thumb-art" aria-hidden="true" style={{ position: "absolute", inset: 0, background: p.bg }}>
      {p.shapes.map((st, i) => (
        <span key={i} style={st} />
      ))}
    </div>
  );
}

// '공연으로'·'전시로'처럼 받침에 맞는 조사 (받침 없거나 ㄹ이면 '로')
function withRo(word: string) {
  const code = word.charCodeAt(word.length - 1) - 0xac00;
  const jong = code >= 0 && code < 11172 ? code % 28 : 0;
  return jong === 0 || jong === 8 ? "로" : "으로";
}

// 첫 화면 오른쪽: 실제 행사 포스터 3장. 이번 주에 열리는 행사 중 포스터가 있는 것을 유형별로 하나씩 고른다
function pickCuration(items: Activity[]) {
  const withImg = (list: Activity[]) => list.filter((a) => a.image_url);
  let pool = withImg(applyConditions(items, { date: "thisweek" }));
  if (pool.length < 3) pool = withImg(applyConditions(items, {}));
  const out: Activity[] = [];
  for (const t of ["전시", "공연", "축제"]) {
    const f = pool.find((a) => a.activity_type === t && !out.includes(a));
    if (f) out.push(f);
  }
  for (const a of pool) {
    if (out.length >= 3) break;
    if (!out.includes(a)) out.push(a);
  }
  return out.slice(0, 3);
}

function CurationTile({ a, onPick }: { a: Activity; onPick: (a: Activity) => void }) {
  const [imgOk, setImgOk] = useState(true);
  return (
    <button className="cur-tile" onClick={() => onPick(a)} aria-label={`${a.title}로 모임 초안 만들기`}>
      {imgOk && a.image_url ? <img src={a.image_url} alt="" onError={() => setImgOk(false)} /> : <Postcard seed={a.activity_id} />}
      <span className="cur-label">
        <small>
          {a.activity_type}
          {a.region ? ` · ${a.region}` : ""} · {fmtPeriod(a)}
        </small>
        <b>{a.title}</b>
      </span>
    </button>
  );
}

export function Curation({ items, onPick }: { items: Activity[]; onPick: (a: Activity) => void }) {
  const picks = useMemo(() => pickCuration(items), [items]);
  return (
    <figure className="curation">
      <div className="cur-grid">
        {picks.length > 0
          ? picks.map((a) => <CurationTile key={a.activity_id} a={a} onPick={onPick} />)
          : [0, 1, 2].map((i) => (
              <div key={i} className="cur-tile" aria-hidden="true">
                <Postcard seed={i} />
              </div>
            ))}
      </div>
      <figcaption>
        이번 주의 큐레이션
        <span>공공 데이터 속 이번 주 행사 · 포스터를 누르면 모임 초안으로 가요</span>
      </figcaption>
    </figure>
  );
}

export function ActivityCard({ a, onDraft, refNo, prefs }: { a: Activity; onDraft?: (a: Activity) => void; refNo?: number; prefs?: Pref[] }) {
  const [imgOk, setImgOk] = useState(Boolean(a.image_url));
  const age = fmtAge(a);
  const runtime = fmtRuntime(a);
  return (
    <article className="card">
      <div className="thumb">
        {imgOk && a.image_url ? <img src={a.image_url} alt="" loading="lazy" onError={() => setImgOk(false)} /> : <Postcard seed={a.activity_id} />}
        {refNo && <span className="ref-no">[{refNo}]</span>}
      </div>
      <div className="card-body">
        <p className="kicker">
          {a.activity_type}
          {a.region ? ` · ${a.region}` : ""}
        </p>
        <div className="band thin" />
        <h3>{a.title}</h3>
        {(age || runtime) && (
          <div className="card-tags">
            {age && <span className="tag">{age}</span>}
            {runtime && <span className="tag">{runtime}</span>}
          </div>
        )}
        <p className="meta">
          {a.place ?? "장소 정보 없음"}
          <br />
          {fmtPeriod(a)} · {fmtCost(a)}
        </p>
        {prefs && prefs.length > 0 && <EvidenceList a={a} prefs={prefs} />}
        <div className="card-foot">
          <span className="src" title="데이터 출처">
            출처 {SOURCE_LABEL[a.source] ?? a.source}
          </span>
          <div className="card-actions">
            {a.source_url && (
              <a className="btn-ghost sm" href={a.source_url} target="_blank" rel="noreferrer">
                원문 ↗
              </a>
            )}
            {onDraft && (
              <button className="btn sm" onClick={() => onDraft(a)}>
                이 {a.activity_type}
                {withRo(a.activity_type)} 모임 만들기
              </button>
            )}
          </div>
        </div>
      </div>
    </article>
  );
}

// 선호(아이랑·실내…)마다 이 행사에서 찾은 근거. ✅ 데이터 · 🔎 추정(문구 그대로) · ❔ 정보 없음
function EvidenceList({ a, prefs }: { a: Activity; prefs: Pref[] }) {
  const [reported, setReported] = useState<Pref[]>([]);
  return (
    <ul className="evid" aria-label="선호 조건 근거">
      {prefs.map((p) => {
        const e = evidenceFor(a, p);
        const label = PREF_LABEL[p];
        if (e.level === "data") {
          return (
            <li key={p} className={e.ok ? "ev-data" : "ev-against"}>
              <b>{e.ok ? "✅" : "⛔"} {label}</b> {e.text}
            </li>
          );
        }
        if (e.level === "none") {
          return (
            <li key={p} className="ev-none">
              <b>❔ {label}</b> 정보 없음 · 원문에서 확인해 주세요
            </li>
          );
        }
        return (
          <li key={p} className="ev-guess">
            <b>🔎 {label}</b> {e.text} <span className="ev-from">({e.from} · AI 추정)</span>
            {e.quote && (
              <q>
                {e.quote[0]}
                <mark>{e.quote[1]}</mark>
                {e.quote[2]}
              </q>
            )}
            {reported.includes(p) ? (
              <span className="ev-thanks">알려 줘서 고마워요. 태그 개선 기록에 남겨요.</span>
            ) : (
              <button className="ev-report" onClick={() => setReported((r) => [...r, p])}>
                근거가 틀렸어요
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
}

// 단계가 보이는 로딩 + 실제 카드 골격을 닮은 Skeleton Screen (ux-loading.js)
export function StepLoader({ steps, current, slow, onCancel }: { steps: string[]; current: number; slow: boolean; onCancel?: () => void }) {
  const [late, setLate] = useState(false);
  useEffect(() => {
    setLate(false);
    const t = setTimeout(() => setLate(true), 4000);
    return () => clearTimeout(t);
  }, [slow]);
  return (
    <div className="loader" role="status" aria-live="polite">
      <ol className="steps">
        {steps.map((s, i) => (
          <li key={s} className={i < current ? "done" : i === current ? "now" : ""}>
            <span className="dot">{i < current ? "✓" : i + 1}</span>
            {s}
          </li>
        ))}
      </ol>
      {slow && late && (
        <p className="late">
          ⏳ 평소보다 오래 걸리고 있어요. 무료 AI 서버가 깨어나는 중이거나 요청이 몰렸을 수 있어요.
          {onCancel && (
            <button className="btn-ghost sm" onClick={onCancel}>
              그만 기다리고 직접 고르기
            </button>
          )}
        </p>
      )}
      <div className="skeletons" aria-hidden="true">
        {[0, 1, 2].map((i) => (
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
  );
}

export type ErrorKind = "rate_limit" | "server_down";

export function ErrorBox({ kind, onRetry, onFallback, fallbackLabel }: { kind: ErrorKind; onRetry: () => void; onFallback: () => void; fallbackLabel: string }) {
  const msg =
    kind === "rate_limit"
      ? {
          title: "지금 AI 요청 한도에 도달했어요 (HTTP 429 · Rate Limit)",
          body: "무료 등급 분당 요청 상한에 걸렸어요. 약 30~60초 뒤 다시 시도하거나, AI 없이 조건을 직접 골라 바로 찾을 수 있어요. 입력하신 질문은 지워지지 않고 그대로 남아 있어요.",
        }
      : {
          title: "AI 서버에 연결하지 못했어요 (Connection / Cold Start)",
          body: "무료 클라우드 서버(Render)가 잠들어 있으면 깨어나는 데 최대 1분쯤 걸려요. 기다리는 동안 AI 없이 조건 필터로 바로 찾아볼 수 있어요.",
        };
  return (
    <div className="state error" role="alert">
      <div className="state-ico">{kind === "rate_limit" ? "⏳" : "🔌"}</div>
      <div>
        <h3>{msg.title}</h3>
        <p>{msg.body}</p>
        <div className="row">
          <button className="btn" onClick={onRetry}>
            다시 시도
          </button>
          <button className="btn-ghost" onClick={onFallback}>
            {fallbackLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export function Proto({ children }: { children: React.ReactNode }) {
  return <p className="proto-note">🧪 {children}</p>;
}
