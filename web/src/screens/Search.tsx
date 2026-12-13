import { useEffect, useMemo, useRef, useState } from "react";
import type { Activity, City, Conditions, DatePreset, DemoMode, Parsed, Pref } from "../types";
import { fromApiParsed, meaningTerms, parseQuery, toSchemaJson, wait } from "../ai";
import { aiParse, aiRank, fallbackNote } from "../api";
import { useRequestSteps } from "../useRequestSteps";
import { DATE_LABEL, applyConditions, fmtAgeCond, relaxOptions } from "../filters";
import { ActivityCard, Curation, ErrorBox, Proto, StepLoader, type ErrorKind } from "../components";
import { PREFS, PREF_LABEL, rankWithMeaning, summarize } from "../prefs";
import Browse, { BrowseSkeleton, CATS, todayLine } from "./Browse";
const EXAMPLES = ["이번 주말 서울 공연", "이번 주말 아이랑 갈 만한 곳", "아이랑 볼 90분 이하 공연", "주차 편한 실내 데이트"];
const STEPS = ["문장 이해하기", "조건에 맞는 행사 찾기", "결과 정리하기"];
const PAGE = 12;

type Phase = "idle" | "loading" | "confirm" | "error" | "done";

function countRecognized(c: Conditions) {
  return [
    c.city,
    c.region,
    c.type,
    c.date || c.dateFrom || c.dateTo,
    c.free ? "free" : undefined,
    c.maxCost !== undefined ? "cost" : undefined,
    c.ageMonths !== undefined ? "age" : undefined,
    c.maxRuntime !== undefined ? "run" : undefined,
    ...(c.prefs ?? []),
  ].filter(Boolean).length;
}

export default function Search({ items, loading = false, demo, onDraft, onOpen }: { items: Activity[]; loading?: boolean; demo: DemoMode; onDraft: (a: Activity) => void; onOpen: (a: Activity) => void }) {
  const [q, setQ] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [step, setStep] = useRequestSteps(phase === "loading" && demo === "normal", STEPS.length);
  const [fallback, setFallback] = useState("");
  const [slow, setSlow] = useState(false);
  const [err, setErr] = useState<ErrorKind>("rate_limit");
  const [parsed, setParsed] = useState<Parsed | null>(null);
  const [cond, setCond] = useState<Conditions>({});
  const [edited, setEdited] = useState(false);
  const [forceEmpty, setForceEmpty] = useState(false);
  const [showJson, setShowJson] = useState(false);
  const [shown, setShown] = useState(PAGE);
  // 취향어 의미 순위: 걸러내지 않고, 조건으로 거른 후보 안에서 취향어와 의미가 가까운 행사를 위로 올린다
  const [terms, setTerms] = useState<string[]>([]);
  const [meaning, setMeaning] = useState<{ key: string; scores: Map<number, number>; snippets: Map<number, string> } | null>(null);
  const [meaningState, setMeaningState] = useState<"loading" | "done" | "failed">("done");
  const run = useRef(0);
  useEffect(() => () => { run.current++; }, []);

  async function submit(text: string) {
    const query = text.trim();
    if (!query) return;
    const id = ++run.current;
    const delay = 2200;
    setQ(query);
    window.scrollTo({ top: 0, behavior: "smooth" });
    setSlow(demo === "slow");
    setPhase("loading");
    setStep(0);
    setShown(PAGE);
    setShowJson(false);
    setFallback("");

    if (demo === "slow") await wait(delay);
    if (id !== run.current) return;
    if (demo === "rate_limit" || demo === "server_down") {
      setErr(demo);
      setPhase("error");
      return;
    }
    let p: Parsed;
    let usedFallback = "";
    if (demo === "normal") {
      try {
        p = fromApiParsed(await aiParse(query), query);
      } catch (error) {
        p = parseQuery(query);
        usedFallback = fallbackNote(error);
      }
    } else p = parseQuery(query);
    if (id !== run.current) return;
    setFallback(usedFallback);
    if (demo === "unsure") p.confidence = 0.42;
    let forced = false;
    if (demo === "empty") {
      // 실제 데이터로 0건이 되는 조건을 덧붙여서, 아래 "조건 바꾸기" 제안의 건수가 진짜 숫자로 나오게 한다
      const tries: Conditions[] = [{ free: true }, { free: true, date: "today" }, { free: true, date: "today", region: "대덕구" }];
      const hit = tries.find((t) => applyConditions(items, { ...p.conditions, ...t }).length === 0);
      if (hit) p.conditions = { ...p.conditions, ...hit };
      else forced = true;
    }
    setParsed(p);
    setCond(p.conditions);
    const meaningWords = searchTerms(p, query);
    setTerms(demo === "normal" ? meaningWords : []);
    setEdited(false);
    setForceEmpty(forced);
    setStep(1);
    if (demo === "slow") await wait(delay);
    if (id !== run.current) return;
    // 조건이 없어도 취향어("크리스마스 데이트")가 있으면 의미 순서로 바로 보여 준다. 시연용 '확신 낮음'은 그대로 확인 화면
    if (p.confidence < 0.6 && (demo === "unsure" || meaningWords.length === 0)) {
      setPhase("confirm");
      return;
    }
    setStep(2);
    if (demo === "slow") await wait(delay / 2);
    if (id !== run.current) return;
    setPhase("done");
  }

  // AI 없이 조건을 직접 고르는 길. 오류·지연·낮은 확신 어디서든 이리로 빠질 수 있다.
  function manual() {
    run.current++;
    setFallback("");
    setParsed({ conditions: {}, ignored: [], confidence: 1 });
    setCond({});
    setTerms([]);
    setEdited(true);
    setForceEmpty(false);
    setPhase("done");
  }

  // 아래 '공연 · 전시 · 축제' 줄: AI 없이 유형 하나로 바로 찾는다
  function pickType(type: string) {
    run.current++;
    setFallback("");
    setParsed({ conditions: { type }, ignored: [], confidence: 1 });
    setCond({ type });
    setTerms([]);
    setEdited(true);
    setForceEmpty(false);
    setShown(PAGE);
    setShowJson(false);
    setPhase("done");
    setTimeout(() => document.getElementById("results")?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
  }

  // 검색 결과 화면에서 첫 화면(큐레이션·둘러보기)으로 돌아가기
  function reset() {
    run.current++;
    setPhase("idle");
    setParsed(null);
    setCond({});
    setTerms([]);
    setFallback("");
    setQ("");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function update(next: Conditions) {
    setCond(next);
    setEdited(true);
    setForceEmpty(false);
    setShown(PAGE);
  }

  // 조건으로 걸러낸 뒤, 선호(아이랑·실내…)는 근거 있는 행사를 위로 올린다
  const base = useMemo(() => (phase === "done" && !forceEmpty ? applyConditions(items, cond) : []), [phase, forceEmpty, items, cond]);
  const meaningKey = terms.length && base.length ? `${terms.join("|")}#${base.map((a) => a.activity_id).join(",")}` : "";
  const scores = meaning && meaning.key === meaningKey ? meaning : null;
  // 행사 이름을 그대로 친 경우("달빛 옥상 리와인드", "산타")는 AI 없이 제목이 맞는 행사를 맨 위에 둔다
  const titleHits = useMemo(() => {
    const key = norm(q);
    return phase === "done" && key.length >= 2 ? new Set(base.filter((a) => norm(a.title).includes(key)).map((a) => a.activity_id)) : new Set<number>();
  }, [phase, q, base]);
  const results = rankWithMeaning(base, cond.prefs, scores?.scores, titleHits);
  // 의미가 특히 가까운 상위 3분의 1에만 '의미가 가까운 부분'을 보여 준다 (모든 카드에 붙으면 소음)
  const meaningLine = (a: Activity) => {
    if (!scores) return undefined;
    const vals = [...scores.scores.values()];
    const lo = Math.min(...vals), hi = Math.max(...vals), v = scores.scores.get(a.activity_id);
    return v !== undefined && hi > lo && (v - lo) / (hi - lo) >= 2 / 3 ? scores.snippets.get(a.activity_id) : undefined;
  };
  useEffect(() => {
    if (!meaningKey || demo !== "normal" || (meaning && meaning.key === meaningKey)) return;
    let alive = true;
    setMeaningState("loading");
    aiRank(terms, base.map((a) => a.activity_id))
      .then((r) => {
        if (!alive) return;
        setMeaning({
          key: meaningKey,
          scores: new Map(r.scores.map((s) => [s.activity_id, s.score])),
          snippets: new Map(r.scores.map((s) => [s.activity_id, s.snippet])),
        });
        setMeaningState("done");
      })
      .catch(() => alive && setMeaningState("failed")); // 실패하면 기존 순서 그대로 (화면은 막지 않는다)
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meaningKey, demo]);
  const ignoredWords = parsed ? parsed.ignored.filter((w) => !terms.includes(w)) : [];
  // 나이를 숫자로 걸러내면 관람연령 칸이 없는 행사(전시·축제 등)는 빠진다. 몇 건이 빠졌는지 알려 준다
  const ageUnknown =
    phase === "done" && cond.ageMonths !== undefined
      ? applyConditions(items, { ...cond, ageMonths: undefined }).filter((a) => a.min_age_months === null || a.min_age_months === undefined).length
      : 0;
  const relax = phase === "done" && results.length === 0 ? relaxOptions(items, cond) : [];
  const recCount = countRecognized(cond);

  return (
    <section>
      {/* 검색하면 큰 제목·큐레이션을 접고 검색창만 남긴다 → 결과가 첫 화면에 바로 보인다 */}
      <div className={`hero hero-home${phase === "idle" ? "" : " compact"}`}>
        <div className="hero-copy">
        <p className="eyebrow">
          {phase !== "idle" && (
            <button className="back-link" onClick={reset}>
              ← 처음으로
            </button>
          )}
          {todayLine(items, loading)}
        </p>
        <h1>
          주말을
          <br />
          고르다.
        </h1>
        <p className="lead">평소 말하듯 적으면 AI가 날짜·지역·유형·가격 같은 조건으로 걸러 주고, ‘아이랑·실내’처럼 딱 맞는 칸이 없는 말은 근거를 찾아 순서로 반영해요.</p>
        <form
          className="searchbar"
          onSubmit={(e) => {
            e.preventDefault();
            submit(q);
          }}
        >
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="어떤 행사를 찾으세요? 예: 이번 주말 서울 무료 축제" aria-label="찾고 싶은 활동" maxLength={120} />
          {q && phase !== "loading" && (
            <button type="button" className="clear-btn" onClick={() => setQ("")} aria-label="입력 지우기">
              ✕
            </button>
          )}
          <button className="btn" type="submit" disabled={!q.trim() || phase === "loading" || loading}>
            {loading ? "준비 중…" : phase === "loading" ? "찾는 중…" : "검색"}
          </button>
        </form>
        <div className="examples" aria-label="추천 예시 질문">
          <span className="ex-label">예시</span>
          {EXAMPLES.map((ex) => (
            <button key={ex} className="chip-ex" onClick={() => submit(ex)} disabled={phase === "loading" || loading}>
              {ex}
            </button>
          ))}
        </div>
        <p className="disclosure">질문은 외부 AI 모델로 보내지고, AI는 틀릴 수 있어요. 이름·연락처 같은 개인정보는 적지 마세요.</p>
        </div>
        {phase === "idle" && <Curation items={items} onOpen={onOpen} loading={loading} />}
      </div>

      <nav className="cats" aria-label="유형으로 바로 찾기">
        {CATS.map((t) => (
          <button key={t} className={phase === "done" && cond.type === t ? "on" : ""} onClick={() => pickType(t)} disabled={loading}>
            {t}
            {!loading && <sup>{applyConditions(items, { type: t }).length}</sup>}
          </button>
        ))}
      </nav>
      <div id="results" />

      {phase === "idle" && loading && <BrowseSkeleton />}
      {phase === "idle" && !loading && <Browse items={items} onOpen={onOpen} onDraft={onDraft} onMore={pickType} onManual={manual} />}

      {phase === "loading" && <StepLoader steps={STEPS} current={step} slow={slow} onCancel={manual} />}

      {phase === "error" && <ErrorBox kind={err} onRetry={() => submit(q)} onFallback={manual} fallbackLabel="AI 없이 조건 직접 고르기" />}

      {fallback && (phase === "confirm" || phase === "done") && <p className="small muted">{fallback}</p>}

      {phase === "confirm" && parsed && (
        <div className="state confirm">
          <div className="state-ico">🤔</div>
          <div>
            <h3>이렇게 이해했는데, 맞나요?</h3>
            <p>
              문장을 제대로 이해했는지 확실하지 않아서 바로 찾지 않고 먼저 물어볼게요. (알아들은 조건 {countRecognized(parsed.conditions)}개)
            </p>
            <ConditionBar cond={cond} onChange={update} />
            <Ignored words={ignoredWords} />
            <div className="row">
              <button className="btn" onClick={() => setPhase("done")}>
                맞아요, 이대로 찾기
              </button>
              <button className="btn-ghost" onClick={manual}>
                조건 직접 고르기
              </button>
            </div>
          </div>
        </div>
      )}

      {phase === "done" && parsed && (
        <>
          <div className="understood">
            <div className="understood-head">
              <span className="label">{edited ? "직접 고친 조건" : "AI가 이해한 조건"}</span>
              <span className={`conf ${recCount >= 2 ? "hi" : "mid"}`} title="모델의 자체 확신도 숫자 대신 실제로 검증 가능한 조건 수와 검색 건수를 표시합니다 (AI-UX 원칙)">
                ✓ 인식 조건 {recCount}개 · 근거 행사 {results.length}건
              </span>
              {ignoredWords.length > 0 && !edited && <span className="conf mid">⚠️ 미반영 {ignoredWords.length}개</span>}
              <button className="link dev-only" onClick={() => setShowJson((v) => !v)}>
                {showJson ? "스키마 JSON 닫기" : "AI 응답 JSON · 검증 보기"}
              </button>
            </div>
            <ConditionBar cond={cond} onChange={update} />
            <p className="legend small muted">
              <span className="chip mini">조건</span> 맞지 않으면 걸러내요 · <span className="chip pref mini">✨ 선호</span> 걸러내지 않고 근거 있는 행사를 위로 올려요
            </p>
            <MeaningBar terms={terms} state={meaningState} onRemove={(w) => setTerms(terms.filter((x) => x !== w))} />
            <Ignored words={ignoredWords} />
            {showJson && (
              <div className="json-wrap dev-only">
                <p className="json-note">
                  💡 <b>4주차 구조화 출력(Pydantic) &amp; AI-UX 신뢰도 원칙</b>: 모델이 자체 출력한 <code>confidence({parsed.confidence})</code>는 실제 정답 확률이 아니므로, 화면 상단에는 <b>검증 가능한 사실(인식한 조건 {recCount}개 · 매칭 행사 {results.length}건)</b>로 표현합니다.
                </p>
                <pre className="json">{JSON.stringify(toSchemaJson({ ...parsed, conditions: cond }), null, 2)}</pre>
              </div>
            )}
            <p className="small muted">틀렸다면 칩의 ✕를 누르거나 조건을 추가해 바로 고칠 수 있어요. AI를 다시 부르지 않아요.</p>
          </div>

          {ageUnknown > 0 && (
            <p className="ignored">
              관람연령 정보가 없는 행사 <b>{ageUnknown}건</b>(주로 전시·축제)은 나이 조건 때문에 빠졌어요.{" "}
              <button className="link" onClick={() => update({ ...cond, ageMonths: undefined, prefs: Array.from(new Set([...(cond.prefs ?? []), "family" as Pref])) })}>
                빼지 말고 ‘아이랑’ 선호로 바꾸기
              </button>
            </p>
          )}

          {results.length > 0 ? (
            <>
              <div className="res-head">
                <h2>찾은 행사 {results.length}건</h2>
                <p>공공 데이터에 있는 행사만 보여 줘요 · 끝난 행사는 뺐어요</p>
              </div>
              {(cond.prefs ?? []).map((pref) => {
                const s = summarize(results, pref);
                return (
                  <p key={pref} className="pref-sum">
                    <span className="chip pref mini">✨ {PREF_LABEL[pref]}</span>
                    근거: <span className="ev-pill ev-data">✅ 데이터로 확인 {s.data}</span>
                    <span className="ev-pill ev-guess">🔎 설명·장소로 추정 {s.guess}</span>
                    <span className="ev-pill ev-none">❔ 정보 없음 {s.none}</span>
                    {s.against > 0 && <span className="ev-pill ev-against">⛔ 맞지 않음 {s.against}</span>}
                  </p>
                );
              })}
              <div className="grid">
                {results.slice(0, shown).map((a) => (
                  <ActivityCard key={a.activity_id} a={a} onDraft={onDraft} onOpen={onOpen} prefs={cond.prefs} meaning={meaningLine(a)} />
                ))}
              </div>
              {shown < results.length && (
                <button className="btn-ghost more" onClick={() => setShown((n) => n + PAGE)}>
                  {Math.min(PAGE, results.length - shown)}건 더 보기
                </button>
              )}
            </>
          ) : (
            <div className="state empty">
              <div className="state-ico">🔍</div>
              <div>
                <h3>이 조건에 맞는 행사가 없어요. 더 넓게 찾아볼까요?</h3>
                {relax.length > 0 ? (
                  <>
                    <p>조건 하나를 빼면 결과가 늘어나요. 숫자는 지금 데이터로 센 실제 건수예요.</p>
                    <div className="row">
                      {relax.map((r) => (
                        <button key={r.label} className="chip-ex" onClick={() => update(r.next)}>
                          {r.label} · {r.count}건
                        </button>
                      ))}
                    </div>
                  </>
                ) : (
                  <p>조건을 하나씩 빼 보거나 다른 말로 다시 물어봐 주세요.</p>
                )}
              </div>
            </div>
          )}
        </>
      )}

      <Proto>Gemini 3.5 Flash-Lite가 문장에서 조건을 찾아요. 연결에 실패하면 예비 AI인 Groq를 쓰고, 둘 다 실패하면 규칙 검색으로 찾아요. 행사 목록은 공공 API에서 모은 자료예요.</Proto>
    </section>
  );
}

const norm = (s: string) => s.replace(/\s+/g, "").toLowerCase();

// 의미 순서에 쓸 말. AI가 아무것도 못 알아들었으면(행사 이름·처음 보는 말) 입력 전체를 의미 검색어로 쓴다.
// "주차 편한 곳"처럼 알아들었지만 근거가 없어 뺀 말이 있으면 그대로 '미반영'으로 둔다
function searchTerms(p: Parsed, query: string): string[] {
  const words = meaningTerms(p);
  if (words.length || p.ignored.length || countRecognized(p.conditions) > 0) return words;
  const whole = query.trim().slice(0, 30);
  return whole ? [whole] : [];
}

// 🔎 의미 순서: 조건으로 바꾸지 못한 취향어를 걸러내지 않고 순서에만 쓴다. ✕로 빼면 기본 순서로 돌아간다
function MeaningBar({ terms, state, onRemove }: { terms: string[]; state: "loading" | "done" | "failed"; onRemove: (w: string) => void }) {
  if (!terms.length) return null;
  return (
    <p className="meaning-bar small">
      <span className="chip meaning mini">🔎 의미</span>
      {terms.map((w) => (
        <span key={w} className="chip meaning">
          {w}
          <button aria-label={`${w} 의미 순서에서 빼기`} onClick={() => onRemove(w)}>
            ✕
          </button>
        </span>
      ))}
      <span className="muted">
        {state === "loading"
          ? "행사 설명과 비교하는 중…"
          : state === "failed"
            ? "의미 순서를 계산하지 못해 기본 순서로 보여 줘요."
            : "걸러내지 않고, 행사 설명과 의미가 가까운 순서로 올렸어요."}
      </span>
    </p>
  );
}

function Ignored({ words }: { words: string[] }) {
  if (!words.length) return null;
  return (
    <p className="ignored">
      ⚠️ <b>{words.map((w) => `‘${w}’`).join(", ")}</b>은(는) 공공 데이터에 근거를 찾을 정보가 없어서 반영하지 못했어요. 원문 링크나 장소에 직접 확인해 주세요.
    </p>
  );
}

const PRICE_OPTS: [string, Conditions][] = [
  ["무료", { free: true }],
  ["1만원 이하", { maxCost: 10000 }],
  ["3만원 이하", { maxCost: 30000 }],
  ["5만원 이하", { maxCost: 50000 }],
];

const AGE_OPTS: [string, number][] = [
  ["전체 관람가", 0],
  ["36개월 관람 가능", 36],
  ["만 7세(초등) 관람 가능", 84],
  ["만 12세 관람 가능", 144],
];

const RUNTIME_OPTS: [string, number][] = [
  ["60분 이하", 60],
  ["90분 이하", 90],
  ["120분 이하", 120],
];

function ConditionBar({ cond, onChange }: { cond: Conditions; onChange: (c: Conditions) => void }) {
  const [adding, setAdding] = useState(false);
  // kind는 칩 색: 장소 · 유형 · 날짜 · 가격 · 관람 조건
  const chips: { label: string; clear: Conditions; kind: string }[] = [];
  if (cond.city) chips.push({ label: cond.city, clear: { ...cond, city: undefined, region: undefined }, kind: "place" });
  if (cond.region) chips.push({ label: cond.region, clear: { ...cond, region: undefined }, kind: "place" });
  if (cond.type) chips.push({ label: cond.type, clear: { ...cond, type: undefined }, kind: "type" });
  if (cond.date) chips.push({ label: DATE_LABEL[cond.date], clear: { ...cond, date: undefined }, kind: "date" });
  if (cond.dateFrom || cond.dateTo) chips.push({ label: `${cond.dateFrom ?? "…"} ~ ${cond.dateTo ?? "…"}`, clear: { ...cond, dateFrom: undefined, dateTo: undefined }, kind: "date" });
  if (cond.free) chips.push({ label: "무료", clear: { ...cond, free: undefined }, kind: "price" });
  if (cond.maxCost !== undefined) chips.push({ label: `${(cond.maxCost / 10000).toLocaleString("ko-KR")}만 원 이하`, clear: { ...cond, maxCost: undefined }, kind: "price" });
  if (cond.ageMonths !== undefined) chips.push({ label: fmtAgeCond(cond.ageMonths), clear: { ...cond, ageMonths: undefined }, kind: "meta" });
  if (cond.maxRuntime !== undefined) chips.push({ label: `${cond.maxRuntime}분 이하`, clear: { ...cond, maxRuntime: undefined }, kind: "meta" });
  const prefs = cond.prefs ?? [];
  const setPrefs = (next: Pref[]) => onChange({ ...cond, prefs: next.length ? next : undefined });

  return (
    <div className="chips">
      {chips.length === 0 && prefs.length === 0 && <span className="muted small">조건 없음 · 전체에서 찾아요</span>}
      {chips.map((c) => (
        <span key={c.label} className={`chip k-${c.kind}`}>
          {c.label}
          <button aria-label={`${c.label} 조건 빼기`} onClick={() => onChange(c.clear)}>
            ✕
          </button>
        </span>
      ))}
      {prefs.map((p) => (
        <span key={p} className="chip pref" title="걸러내지 않고, 근거 있는 행사를 위로 올려요">
          ✨ {PREF_LABEL[p]}
          <button aria-label={`${PREF_LABEL[p]} 선호 빼기`} onClick={() => setPrefs(prefs.filter((x) => x !== p))}>
            ✕
          </button>
        </span>
      ))}
      <button className={adding ? "add-cond on" : "add-cond"} onClick={() => setAdding((v) => !v)} aria-expanded={adding}>
        {adding ? "닫기 ✕" : "+ 조건 추가"}
      </button>
      {adding && (
        <div className="cond-panel">
        {!cond.city && (
          <label className="cond-field">
            <span>도시</span>
            <select value="" onChange={(e) => onChange({ ...cond, city: e.target.value as City })}>
            <option value="">고르기</option>
            <option>서울</option>
            <option>대전</option>
          </select>
          </label>
        )}
        {!cond.type && (
          <label className="cond-field">
            <span>유형</span>
            <select value="" onChange={(e) => onChange({ ...cond, type: e.target.value })}>
            <option value="">고르기</option>
            <option>공연</option>
            <option>축제</option>
            <option>전시</option>
          </select>
          </label>
        )}
        {!cond.date && !cond.dateFrom && !cond.dateTo && (
          <label className="cond-field">
            <span>날짜</span>
            <select value="" onChange={(e) => onChange({ ...cond, date: e.target.value as DatePreset })}>
            <option value="">고르기</option>
            {(Object.keys(DATE_LABEL) as DatePreset[]).map((k) => (
              <option key={k} value={k}>
                {DATE_LABEL[k]}
              </option>
            ))}
          </select>
          </label>
        )}
        {!cond.free && cond.maxCost === undefined && (
          <label className="cond-field">
            <span>가격</span>
            <select value="" onChange={(e) => onChange({ ...cond, ...PRICE_OPTS[Number(e.target.value)][1] })}>
            <option value="">고르기</option>
            {PRICE_OPTS.map(([label], i) => (
              <option key={label} value={i}>
                {label}
              </option>
            ))}
          </select>
          </label>
        )}
        {cond.ageMonths === undefined && (
          <label className="cond-field">
            <span>관람연령</span>
            <select value="" onChange={(e) => onChange({ ...cond, ageMonths: Number(e.target.value) })}>
            <option value="">고르기</option>
            {AGE_OPTS.map(([label, m]) => (
              <option key={m} value={m}>
                {label}
              </option>
            ))}
          </select>
          </label>
        )}
        {cond.maxRuntime === undefined && (
          <label className="cond-field">
            <span>러닝타임</span>
            <select value="" onChange={(e) => onChange({ ...cond, maxRuntime: Number(e.target.value) })}>
            <option value="">고르기</option>
            {RUNTIME_OPTS.map(([label, m]) => (
              <option key={m} value={m}>
                {label}
              </option>
            ))}
          </select>
          </label>
        )}
        {prefs.length < PREFS.length && (
          <label className="cond-field">
            <span>선호 (걸러내지 않고 위로 올려요)</span>
            <select value="" onChange={(e) => setPrefs([...prefs, e.target.value as Pref])}>
            <option value="">고르기</option>
            {PREFS.filter((p) => !prefs.includes(p)).map((p) => (
              <option key={p} value={p}>
                {PREF_LABEL[p]}
              </option>
            ))}
          </select>
          </label>
        )}
        </div>
      )}
    </div>
  );
}
