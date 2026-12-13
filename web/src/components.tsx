import { useEffect, useMemo, useRef, useState } from "react";
import type { Activity, Pref } from "./types";
import { SOURCE_LABEL, applyConditions, deadline, fmtAge, fmtCost, fmtPeriod, fmtRuntime } from "./filters";
import { PREF_LABEL, detailOf, evidenceFor } from "./prefs";
import { fmtMeetAt, useMeetups } from "./meetups";
import { getActivityDetail, type AiChunk, type ActivityDetailResponse } from "./api";
import { MAX_PICKS, togglePick, useShortlist } from "./shortlist";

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

// a(행사)를 주면 도형 위에 유형·제목을 크게 써서 '글자 포스터'로 보여 준다 (포스터를 못 불러와도 어떤 행사인지 보이게)
export function Postcard({ seed, a }: { seed: number; a?: Activity }) {
  const p = POSTCARDS[seed % POSTCARDS.length];
  return (
    <div className={`thumb-art${a ? " typo" : ""} pc-${seed % POSTCARDS.length}`} aria-hidden="true" style={{ position: "absolute", inset: 0, background: p.bg }}>
      {p.shapes.map((st, i) => (
        <span key={i} style={st} />
      ))}
      {a && (
        <span className="typo-text">
          <small>{a.activity_type}</small>
          <b>{a.title}</b>
        </span>
      )}
    </div>
  );
}

// 곧 끝나는 행사: '오늘 마감'·'내일 마감'·'D-3'. 여유가 있으면 아무것도 안 그린다
export function DeadlineBadge({ a, floating = false }: { a: Activity; floating?: boolean }) {
  const d = deadline(a);
  if (!d) return null;
  return <span className={`dl-badge ${d.level}${floating ? " floating" : ""}`}>⌛ {d.text}</span>;
}

// ♡ 후보에 담기. 이미 담겼으면 ♥. 가득 차면 잠깐 안내
export function PickButton({ a, variant = "icon" }: { a: Activity; variant?: "icon" | "wide" }) {
  const picks = useShortlist();
  const on = picks.includes(a.activity_id);
  const [full, setFull] = useState(false);
  const click = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!togglePick(a.activity_id)) {
      setFull(true);
      setTimeout(() => setFull(false), 2200);
    }
  };
  const label = on ? `${a.title} 후보에서 빼기` : `${a.title} 후보에 담기`;
  return (
    <button className={`pick-btn ${variant}${on ? " on" : ""}`} onClick={click} aria-pressed={on} aria-label={label} title={on ? "후보에서 빼기" : "같이 갈 후보에 담기"}>
      <span aria-hidden="true">{on ? "♥" : "♡"}</span>
      {variant === "wide" && <span>{on ? "후보에 담김" : "후보에 담기"}</span>}
      {full && <span className="pick-full" role="status">후보는 {MAX_PICKS}개까지예요</span>}
    </button>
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

function CurationTile({ a, onOpen }: { a: Activity; onOpen: (a: Activity) => void }) {
  const [imgOk, setImgOk] = useState(true);
  return (
    <button className="cur-tile" onClick={() => onOpen(a)} aria-label={`${a.title} 자세히 보기`}>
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

export function Curation({ items, onOpen, loading }: { items: Activity[]; onOpen: (a: Activity) => void; loading?: boolean }) {
  const picks = useMemo(() => pickCuration(items), [items]);
  return (
    <figure className="curation">
      <div className="cur-grid">
        {loading
          ? [0, 1, 2].map((i) => <div key={i} className="cur-tile skeleton" aria-hidden="true" />)
          : picks.length > 0
          ? picks.map((a) => <CurationTile key={a.activity_id} a={a} onOpen={onOpen} />)
          : [0, 1, 2].map((i) => (
              <div key={i} className="cur-tile" aria-hidden="true">
                <Postcard seed={i} />
              </div>
            ))}
      </div>
      <figcaption>
        이번 주의 큐레이션
        <span>공공 데이터 속 이번 주 행사 · 포스터를 누르면 자세히 볼 수 있어요</span>
      </figcaption>
    </figure>
  );
}

// 이 행사에 열린 모임 (지난 모임은 뺌). 없으면 아무것도 안 그린다.
// 누르면: 모임이 하나면 바로 그 모임방, 여럿이면 자세히 보기(모임 목록이 있는 패널)
function MeetBadge({ a, onOpen }: { a: Activity; onOpen?: (a: Activity) => void }) {
  const ms = useMeetups(a.activity_id);
  if (!ms.length) return null;
  const people = ms.reduce((n, m) => n + m.participant_count, 0);
  const go = () => {
    if (ms.length > 1 && onOpen) onOpen(a);
    else location.hash = `#room-${ms[0].meetup_id}`;
  };
  return (
    <button type="button" className="tag meet meet-btn" onClick={go} title={ms.length > 1 ? "열린 모임 보기" : "모임방으로 가기"}>
      모임 {ms.length} · {people}명 참여 중 →
    </button>
  );
}

export function ActivityCard({ a, onDraft, onOpen, refNo, prefs, meaning }: { a: Activity; onDraft?: (a: Activity) => void; onOpen?: (a: Activity) => void; refNo?: number; prefs?: Pref[]; meaning?: string }) {
  const [imgOk, setImgOk] = useState(Boolean(a.image_url));
  const age = fmtAge(a);
  const runtime = fmtRuntime(a);
  const thumbInner = (
    <>
      {imgOk && a.image_url ? <img src={a.image_url} alt="" loading="lazy" onError={() => setImgOk(false)} /> : <Postcard seed={a.activity_id} a={a} />}
      {refNo && <span className="ref-no">[{refNo}]</span>}
      {onOpen && (
        <span className="thumb-hover" aria-hidden="true">
          <span>
            {fmtPeriod(a)} · {fmtCost(a)}
          </span>
          <b>자세히 보기 →</b>
        </span>
      )}
    </>
  );
  return (
    <article className="card">
      <div className="thumb-wrap">
      <PickButton a={a} />
      <DeadlineBadge a={a} floating />
      {onOpen ? (
        <button className="thumb thumb-btn" onClick={() => onOpen(a)} aria-label={`${a.title} 자세히 보기`}>
          {thumbInner}
        </button>
      ) : (
        <div className="thumb">{thumbInner}</div>
      )}
      </div>
      <div className="card-body">
        <p className="kicker">
          {a.activity_type}
          {a.region ? ` · ${a.region}` : ""}
        </p>
        <div className="band thin" />
        <h3>
          {onOpen ? (
            <button className="title-btn" onClick={() => onOpen(a)}>
              {a.title}
            </button>
          ) : (
            a.title
          )}
        </h3>
        <div className="card-tags">
          <MeetBadge a={a} onOpen={onOpen} />
          {age && <span className="tag">{age}</span>}
          {runtime && <span className="tag">{runtime}</span>}
        </div>
        <p className="meta">
          {a.place ?? "장소 정보 없음"}
          <br />
          {fmtPeriod(a)} · {fmtCost(a)}
        </p>
        {prefs && prefs.length > 0 && <EvidenceList a={a} prefs={prefs} />}
        {meaning && (
          <p className="meaning-line small">
            🔎 의미가 가까운 부분: <q>{meaning}…</q>
          </p>
        )}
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
              <button className="btn sm card-cta" onClick={() => onDraft(a)}>
                이 {a.activity_type}
                {withRo(a.activity_type)} 모임 만들기 +
              </button>
            )}
          </div>
        </div>
      </div>
    </article>
  );
}

// 동행 플래너 답변 아래의 작은 근거 줄: [번호] 포스터 · 제목 · 기간·장소·가격
export function SourceRow({ a, refNo, score, chunks, onOpen, onDraft, prefs }: { a: Activity; refNo: number; score?: number; chunks?: AiChunk[]; onOpen: (a: Activity) => void; onDraft: (a: Activity) => void; prefs?: Pref[] }) {
  const [imgOk, setImgOk] = useState(Boolean(a.image_url));
  return (
    <div className="src-row">
      <span className="src-no">{refNo}</span>
      <button className="src-thumb" onClick={() => onOpen(a)} aria-label={`${a.title} 자세히 보기`}>
        {imgOk && a.image_url ? <img src={a.image_url} alt="" loading="lazy" onError={() => setImgOk(false)} /> : <Postcard seed={a.activity_id} />}
      </button>
      <div className="src-body">
        <p className="kicker">
          {a.activity_type}
          {a.region ? ` · ${a.region}` : ""} {score !== undefined && <span className="score-inline">유사도 {score.toFixed(2)}</span>}
        </p>
        <button className="title-btn src-title" onClick={() => onOpen(a)}>
          {a.title}
        </button>
        <p className="meta">
          {fmtPeriod(a)} · {a.place ?? "장소 정보 없음"} · {fmtCost(a)}
        </p>
        <MeetBadge a={a} onOpen={onOpen} />
        {prefs && prefs.length > 0 && <EvidenceList a={a} prefs={prefs} />}
        {chunks && chunks.length > 0 && (
          <details className="source-evidence">
            <summary>근거 원문 보기</summary>
            {chunks.map((chunk) => <SourceChunk key={chunk.chunk_id} chunk={chunk} />)}
          </details>
        )}
      </div>
      <div className="src-actions">
        <button className="btn-ghost sm" onClick={() => onOpen(a)}>
          자세히
        </button>
        <button className="btn sm card-cta" onClick={() => onDraft(a)}>
          모임 만들기 +
        </button>
      </div>
    </div>
  );
}

const CHUNK_LABEL: Record<AiChunk["kind"], string> = { meta: "기본 정보", detail: "상세 설명", image: "포스터 이미지 판독" };

function SourceChunk({ chunk }: { chunk: AiChunk }) {
  const [expanded, setExpanded] = useState(false);
  const long = chunk.content.length > 300;
  return (
    <div className="source-chunk">
      <span className="badge ai">{CHUNK_LABEL[chunk.kind] ?? "근거 자료"}</span>
      <p>{long && !expanded ? `${chunk.content.slice(0, 300)}…` : chunk.content}</p>
      {long && <button type="button" className="link" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>{expanded ? "접기" : "전체 보기"}</button>}
    </div>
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
      {late && (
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

// 행사 자세히 보기: 오른쪽에서 열리는 패널. 포스터·기간·장소·가격·소개와 "같이 갈 사람 모으기"
export function DetailPanel({ a, onClose, onDraft }: { a: Activity; onClose: () => void; onDraft: (a: Activity) => void }) {
  const [imgOk, setImgOk] = useState(Boolean(a.image_url));
  const [more, setMore] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [latest, setLatest] = useState<{ id: number; detail: ActivityDetailResponse["detail"] } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setLatest(null);
    const timer = setTimeout(() => controller.abort(), 15000);
    getActivityDetail(a.activity_id, controller.signal)
      .then((response) => {
        if (active && !controller.signal.aborted) setLatest({ id: a.activity_id, detail: response.detail });
      })
      .catch(() => { /* 연결 실패·시간 초과 때는 저장된 상세 설명을 유지한다. */ })
      .finally(() => clearTimeout(timer));
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [a.activity_id]);
  useEffect(() => {
    setImgOk(Boolean(a.image_url));
    setMore(false);
    const prev = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
      prev?.focus();
    };
  }, [a.activity_id]);

  // description은 "사실 · 사실 · 출처: …" 모양이다
  const facts = (a.description ?? "").split(" · ").map((f) => f.trim()).filter(Boolean);
  const credit = facts.filter((f) => f.startsWith("출처"));
  const info = facts.filter((f) => !f.startsWith("출처"));
  const detail = latest?.id === a.activity_id ? latest.detail : null;
  const detailText = detail?.detail_text?.trim();
  const imageText = detail?.image_text?.trim();
  const long = detailText || imageText || detailOf(a);
  const fromImage = !detailText && Boolean(imageText);
  const age = fmtAge(a);
  const runtime = fmtRuntime(a);
  const mapUrl = `https://map.naver.com/p/search/${encodeURIComponent(a.place ?? a.title)}`;
  const meetups = useMeetups(a.activity_id);

  return (
    <div className="drawer-bg" onClick={onClose}>
      <aside className="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title" onClick={(e) => e.stopPropagation()}>
        <button ref={closeRef} className="drawer-close" onClick={onClose} aria-label="닫기">
          ✕
        </button>
        <div className="drawer-poster">
          {imgOk && a.image_url ? <img src={a.image_url} alt={`${a.title} 포스터`} onError={() => setImgOk(false)} /> : <Postcard seed={a.activity_id} a={a} />}
        </div>
        <div className="drawer-body">
          <p className="kicker">
            {a.activity_type}
            {a.region ? ` · ${a.region}` : ""}
          </p>
          <h2 id="drawer-title">{a.title}</h2>
          <dl className="facts">
            <dt>기간</dt>
            <dd>
              {fmtPeriod(a)} <DeadlineBadge a={a} />
            </dd>
            <dt>장소</dt>
            <dd>{a.place ?? "장소 정보 없음"}</dd>
            <dt>가격</dt>
            <dd>{fmtCost(a)}</dd>
            {age && (
              <>
                <dt>관람</dt>
                <dd>{age}</dd>
              </>
            )}
            {runtime && (
              <>
                <dt>시간</dt>
                <dd>{runtime}</dd>
              </>
            )}
          </dl>
          {info.length > 0 && (
            <ul className="drawer-info">
              {info.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          )}
          {long && (
            <div className="drawer-long">
              <h3>소개 {fromImage && <span className="badge ai">포스터 이미지 판독</span>}</h3>
              <p className={more ? "" : "clamp"}>{long}</p>
              {long.length > 200 && (
                <button className="link" onClick={() => setMore((v) => !v)}>
                  {more ? "접기" : "더 보기"}
                </button>
              )}
            </div>
          )}
          <div className="drawer-meet">
            <h3>이 행사에 열린 모임</h3>
            {meetups.length > 0 && <p className="muted small drawer-meet-hint">모임을 누르면 모임방에서 대화를 보고 같이 갈 수 있어요.</p>}
            {meetups.length > 0 ? (
              <ul>
                {meetups.map((m) => (
                  <li key={m.meetup_id}>
                    <a href={`#room-${m.meetup_id}`} onClick={onClose} aria-label={`${m.name} 모임방 열기`}>
                      <b>{m.name}</b>
                      <span>
                        {fmtMeetAt(m.meet_at)}
                        {m.place_name ? ` · ${m.place_name}` : ""}
                      </span>
                      <em>
                        {m.participant_count}/{m.capacity}명
                        <small>{m.participant_count >= m.capacity ? "마감 · 구경하기" : "모임방 →"}</small>
                      </em>
                    </a>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted small">아직 열린 모임이 없어요. 첫 모임을 열면 같이 갈 사람이 여기서 찾아와요.</p>
            )}
          </div>
          <p className="src">{credit.length ? credit.join(" · ") : `출처 ${SOURCE_LABEL[a.source] ?? a.source}`}</p>
        </div>
        <div className="drawer-actions">
          <button className="btn" onClick={() => onDraft(a)}>
            {meetups.length ? "새 모임 열기" : "같이 갈 사람 모으기"}
          </button>
          <PickButton a={a} variant="wide" />
          {a.source_url && (
            <a className="btn-ghost" href={a.source_url} target="_blank" rel="noreferrer">
              원문 ↗
            </a>
          )}
          {a.place && (
            <a className="btn-ghost" href={mapUrl} target="_blank" rel="noreferrer">
              지도 ↗
            </a>
          )}
        </div>
      </aside>
    </div>
  );
}

export type ErrorKind = "rate_limit" | "server_down";

export function ErrorBox({ kind, onRetry, onFallback, fallbackLabel }: { kind: ErrorKind; onRetry: () => void; onFallback: () => void; fallbackLabel: string }) {
  const msg =
    kind === "rate_limit"
      ? {
          title: "지금 AI 요청이 너무 많아요",
          tech: "HTTP 429 · Rate Limit",
          body: "무료 등급 분당 요청 상한에 걸렸어요. 약 30~60초 뒤 다시 시도하거나, AI 없이 조건을 직접 골라 바로 찾을 수 있어요. 입력하신 질문은 지워지지 않고 그대로 남아 있어요.",
        }
      : {
          title: "AI 서버에 연결하지 못했어요",
          tech: "Connection / Cold Start",
          body: "무료 클라우드 서버(Render)가 잠들어 있으면 깨어나는 데 최대 1분쯤 걸려요. 기다리는 동안 AI 없이 조건 필터로 바로 찾아볼 수 있어요.",
        };
  return (
    <div className="state error" role="alert">
      <div className="state-ico">{kind === "rate_limit" ? "⏳" : "🔌"}</div>
      <div>
        <h3>
          {msg.title} <span className="dev-only tech">({msg.tech})</span>
        </h3>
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
  return <p className="proto-note dev-only">🧪 {children}</p>;
}
