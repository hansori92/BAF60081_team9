import { useEffect, useRef, useState } from "react";
import type { Activity, Conditions, DemoMode } from "../types";
import { answerWithRag, fromApiAnswer, wait, type RagAnswer } from "../ai";
import { aiAsk, aiFeedback, fallbackNote } from "../api";
import { useRequestSteps } from "../useRequestSteps";
import { ErrorBox, SourceRow, Proto, StepLoader, type ErrorKind } from "../components";
import { DATE_LABEL, fmtAgeCond } from "../filters";
import { PREF_LABEL } from "../prefs";

const EXAMPLES = [
  "진시황 관련 연극 있어?",
  "'V 에버 애프터 [대학로]'랑 '브로큰 넘버스 (BROKEN NUMBERS)' 티켓 가격과 공연장 비교해줘.",
  "서울 강남구 '강남아이즈 미디어 윈터페스타' 행사장 주차장 위치랑 주차 요금 알려줘.",
  "'대전예술의전당 송년음악회: Romantic Winter Night'랑 '제201회 대전시립연정국악단 정기공연: 송년음악회' 가격과 장소 비교해줘.",
];
const STEPS = ["질문 이해하기", "행사 자료에서 근거 찾기", "근거로만 답변 쓰기", "답변과 출처 대조하기"];
const DOWN_REASONS = ["질문 조건과 다른 행사", "날짜·가격 정보 불일치", "설명·근거가 부족함"];

type Turn = { q: string; a: RagAnswer; fallback?: string; vote?: "up" | "down"; reason?: string; traceOpen?: boolean; copied?: boolean };

function conditionSummary(c: Conditions) {
  const parts = [
    c.city, c.region, c.type,
    c.date ? DATE_LABEL[c.date] : null,
    c.dateFrom || c.dateTo ? `${c.dateFrom ?? "시작일 제한 없음"} ~ ${c.dateTo ?? "종료일 제한 없음"}` : null,
    c.free ? "무료" : null,
    c.maxCost !== undefined ? `${c.maxCost.toLocaleString()}원 이하` : null,
    c.ageMonths !== undefined ? fmtAgeCond(c.ageMonths) : null,
    c.maxRuntime !== undefined ? `${c.maxRuntime}분 이하` : null,
    ...(c.prefs ?? []).map((p) => PREF_LABEL[p]),
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : "지역·날짜·유형 등 제한 조건 없음";
}

function VerificationBadge({ a }: { a: RagAnswer }) {
  const dropped = a.dropped?.length ?? 0;
  if (a.noEvidence) return <span className="badge warn">⚠️ 근거 없음 · 답변 보류</span>;
  if (a.trace?.reason === "price_unknown") {
    return <span className="badge warn">가격이 자료에 없어 무료·예산 조건을 확인할 수 없어요{dropped > 0 ? ` (${dropped}문장 제외)` : ""}</span>;
  }
  if (dropped > 0) return <span className="badge ok">검증을 통과한 문장만 보여요 ({dropped}문장 제외)</span>;
  if (a.trace?.model) return <span className="badge ok">✓ 답변을 코드로 출처와 대조했어요</span>;
  return <span className="badge">행사 자료를 바탕으로 안내해요</span>;
}

function AnswerTrace({ a }: { a: RagAnswer }) {
  const trace = a.trace;
  const times = trace?.timings_ms;
  const ms = (value?: number) => value === undefined ? "시간 기록 없음" : `${Math.round(value).toLocaleString()} ms`;
  const searchMs = times ? times.filter + times.embed + times.search : undefined;
  const scores = trace?.retrieved?.map((hit) => hit.score).filter(Number.isFinite) ?? [];
  const topScore = scores.length ? Math.max(...scores).toFixed(2) : "기록 없음";
  const dropped = a.dropped?.length ?? 0;
  const verified = trace?.reason === "price_unknown"
    ? "가격 미기재 안내를 코드로 작성"
    : dropped > 0 ? `제거된 문장 ${dropped}개`
    : a.noEvidence ? "근거 부족으로 답변 보류"
    : trace?.model ? "통과" : "코드 검증 기록 없음";
  return (
    <div className="trace-box">
      {trace?.cache_hit && <p className="trace-cache">같은 질문 저장본(외부 AI 0건)</p>}
      <ol className="trace-steps">
        <li>
          <b>① 조건 추출</b>
          <span>{conditionSummary(a.parsed.conditions)} · {ms(times?.parse)}{trace?.parse_error ? " · AI 조건 추출 실패" : ""}</span>
        </li>
        <li>
          <b>② 검색</b>
          <span>
            {trace
              ? `후보 ${trace.candidates ?? 0}건 · 상위 근거 ${trace.retrieved?.length ?? 0}개 · 답변 출처 ${a.sources.length}건 · 최고 유사도 ${topScore}`
              : `규칙 검색 · 답변 출처 ${a.sources.length}건 · 유사도 기록 없음`} · {ms(searchMs)}
            {times && <small>조건 필터 {ms(times.filter)} · 임베딩 {ms(times.embed)} · 검색 {ms(times.search)}</small>}
          </span>
        </li>
        <li>
          <b>③ 생성</b>
          <span>
            {trace?.model ?? (trace ? "AI 답변 생성 안 함" : "규칙으로 자료 안내")} · 프롬프트 {trace?.prompt_version ?? "기록 없음"} · {trace?.tokens
              ? `토큰 입력 ${trace.tokens.prompt_tokens.toLocaleString()} / 출력 ${trace.tokens.completion_tokens.toLocaleString()}`
              : "토큰 기록 없음"} · {ms(times?.generate)}
          </span>
        </li>
        <li><b>④ 코드 검증</b><span>{verified} · {ms(times?.verify)}</span></li>
      </ol>
      {!!trace?.masked && <p>개인정보로 보이는 글 {trace.masked}곳을 가리고 처리했어요.</p>}
      <details className="trace-raw">
        <summary>원본 JSON 보기</summary>
        <pre>{JSON.stringify({ trace: trace ?? null, dropped: a.dropped ?? [] }, null, 2)}</pre>
      </details>
    </div>
  );
}

export default function Ask({ items, demo, onDraft, onOpen }: { items: Activity[]; demo: DemoMode; onDraft: (a: Activity) => void; onOpen: (a: Activity) => void }) {
  const [q, setQ] = useState("");
  // 질문은 매번 독립으로 AI에 보낸다(앞 대화를 넘기지 않는다). 그래서 채팅처럼 쌓지 않고
  // 검색처럼 지금 질문의 답 하나만 보여 주고, 지난 질문은 위에 회색 칩으로 남겨 다시 볼 수 있게 한다.
  const [turns, setTurns] = useState<Turn[]>([]);
  const [cur, setCur] = useState(-1);
  const [loading, setLoading] = useState(false);
  const [step, setStep] = useRequestSteps(loading && demo === "normal", STEPS.length);
  const [err, setErr] = useState<{ kind: ErrorKind; q: string } | null>(null);
  const [hl, setHl] = useState<string | null>(null);
  const run = useRef(0);
  const feedbackQueue = useRef(Promise.resolve());
  useEffect(() => () => { run.current++; }, []);

  async function ask(text: string) {
    const question = text.trim();
    if (!question) return;
    const id = ++run.current;
    const delay = 2000;
    setErr(null);
    setQ(question);
    setLoading(true);
    setStep(0);
    for (let i = 0; demo !== "normal" && i < STEPS.length; i++) {
      setStep(i);
      if (demo === "slow") await wait(delay);
      if (id !== run.current) return;
      if (i === 0 && (demo === "rate_limit" || demo === "server_down")) {
        setLoading(false);
        setErr({ kind: demo, q: question });
        return;
      }
    }
    let a: RagAnswer;
    let fallback = "";
    if (demo === "normal") {
      try {
        a = fromApiAnswer(await aiAsk(question), question);
      } catch (error) {
        a = answerWithRag(question, items);
        fallback = fallbackNote(error);
      }
    } else a = demo === "empty" ? answerWithRag("", []) : answerWithRag(question, items);
    if (id !== run.current) return;
    setTurns((t) => {
      setCur(t.length);
      return [...t, { q: question, a, fallback }];
    });
    setLoading(false);
  }

  function jump(turn: number, ref: number) {
    const key = `t${turn}-ref-${ref}`;
    setHl(key);
    document.getElementById(key)?.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => setHl(null), 1600);
  }

  function updateTurn(idx: number, patch: Partial<Turn>) {
    const turn = turns[idx];
    const vote = patch.vote ?? turn?.vote;
    const logId = turn?.a.log_id;
    if ((patch.vote || patch.reason) && vote && logId != null) {
      // 👎 직후 사유를 골라도 나중 요청의 사유가 앞선 요청에 덮이지 않게 순서대로 보낸다.
      feedbackQueue.current = feedbackQueue.current
        .then(() => aiFeedback(logId, vote, patch.reason ?? turn.reason))
        .then(() => {}, () => {});
    }
    setTurns((all) => all.map((x, i) => (i === idx ? { ...x, ...patch } : x)));
  }

  function copyTurn(idx: number, t: Turn) {
    const plain = t.a.sentences.map((s) => s.text + (s.refs.length ? ` [${s.refs.join(",")}]` : "")).join(" ");
    navigator.clipboard?.writeText(plain);
    updateTurn(idx, { copied: true });
    setTimeout(() => updateTurn(idx, { copied: false }), 1500);
  }

  // 지난 질문: 같은 질문은 가장 최근 것 하나만, 최신순, 지금 보는 질문은 뺀다
  const history: [string, number][] = [];
  for (let i = turns.length - 1; i >= 0; i--) {
    if (i !== cur && turns[i].q !== turns[cur]?.q && !history.some(([q2]) => q2 === turns[i].q)) history.push([turns[i].q, i]);
  }
  const shown = cur >= 0 && !loading && !err ? [[turns[cur], cur] as const] : [];

  return (
    <section>
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">물어볼래? · 02</p>
          <div className="band" />
          <h1>
            물으면, <em>근거부터</em> 찾아요
          </h1>
          <p className="strip">Answers with sources</p>
          <p className="lead">모은 행사 자료에서 근거를 찾아 답하고, 문장마다 어느 자료에서 왔는지 번호로 보여 줘요. 근거가 없으면 지어내지 않아요.</p>
        </div>
      </div>

      <form
        className="searchbar ask-top"
        onSubmit={(e) => {
          e.preventDefault();
          ask(q);
        }}
      >
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="행사에 대해 물어보세요 (예: 이번 주말 종로구 공연 추천해줘)" aria-label="질문" maxLength={200} />
        {q && !loading && (
          <button type="button" className="clear-btn" onClick={() => setQ("")} aria-label="입력 지우기">
            ✕
          </button>
        )}
        <button className="btn" disabled={!q.trim() || loading}>
          {loading ? "답변 생성 중…" : "물어보기"}
        </button>
      </form>
      {history.length > 0 && (
        <p className="ask-history small">
          <span>지난 질문</span>
          {history.slice(0, 8).map(([text, i]) => (
            <button key={i} className="ask-past" onClick={() => { setCur(i); setQ(text); setErr(null); }} title="다시 보기 (AI를 다시 부르지 않아요)">
              {text.length > 24 ? `${text.slice(0, 24)}…` : text}
            </button>
          ))}
          <button className="link" onClick={() => { setTurns([]); setCur(-1); setQ(""); }}>
            기록 지우기
          </button>
        </p>
      )}
      <p className="small muted ask-note">앞 대화는 기억하지 않아요. 이어서 물을 땐 궁금한 내용을 처음부터 적어 주세요.</p>

      <div className="thread" aria-live="polite" aria-label="물어볼래? AI 답변">
        {turns.length === 0 && !loading && !err && (
          <div className="state hint">
            <div className="state-ico">🧭</div>
            <div>
              <h3>이렇게 물어보세요 (클릭하면 바로 질문해요)</h3>
              <p className="small muted">행사 내용부터 가격·장소 비교까지, 자료에서 확인한 내용으로 답해요.</p>
              <div className="row">
                {EXAMPLES.map((ex) => (
                  <button key={ex} className="chip-ex" onClick={() => ask(ex)}>
                    {ex}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {shown.map(([t, ti]) => (
          <div key={ti} className="turn">
            <div className="bubble me">{t.q}</div>
            <div className={`bubble ai ${t.a.noEvidence ? "noev" : ""}`}>
              <div className="bubble-head">
                <VerificationBadge a={t.a} />
                <button className="trace-btn" onClick={() => updateTurn(ti, { traceOpen: !t.traceOpen })}>
                  {t.traceOpen ? "처리 과정 접기 ▴" : "처리 과정 보기 ▾"}
                </button>
              </div>

              {t.fallback && <p className="small muted">{t.fallback}</p>}

              {t.traceOpen && <AnswerTrace a={t.a} />}

              <p>
                {t.a.sentences.map((s, si) => (
                  <span key={si}>
                    {s.text}
                    {s.refs.map((r) => (
                      <button key={r} className="fn" onClick={() => jump(ti, r)} aria-label={`출처 ${r}번 보기`}>
                        [{r}]
                      </button>
                    ))}{" "}
                  </span>
                ))}
              </p>

              <div className="vote">
                <button className="btn-ghost sm" onClick={() => copyTurn(ti, t)}>
                  {t.copied ? "✓ 복사됨" : "📋 복사"}
                </button>
                <button className="btn-ghost sm" onClick={() => ask(t.q)} disabled={loading}>
                  🔄 다시 생성
                </button>
                <span className="vote-sep">|</span>
                {t.vote === "up" ? (
                  <span className="small muted">👍 도움이 됐다니 다행이에요! 답변 품질 기록에 반영할게요.</span>
                ) : t.vote === "down" ? (
                  <div className="down-reasons">
                    {t.reason ? (
                      <span className="small muted">✓ ‘{t.reason}’ 의견을 기록했어요. 프롬프트·검색 개선에 반영할게요.</span>
                    ) : (
                      <>
                        <span className="small muted">어떤 점이 아쉬웠나요?</span>
                        {DOWN_REASONS.map((r) => (
                          <button key={r} className="chip-reason" onClick={() => updateTurn(ti, { reason: r })}>
                            {r}
                          </button>
                        ))}
                      </>
                    )}
                  </div>
                ) : (
                  <>
                    <span className="small muted">도움이 됐나요?</span>
                    {(["up", "down"] as const).map((v) => (
                      <button key={v} className="btn-ghost sm" onClick={() => updateTurn(ti, { vote: v })}>
                        {v === "up" ? "👍" : "👎"}
                      </button>
                    ))}
                  </>
                )}
              </div>
            </div>
            {t.a.sources.length > 0 && (
              <div className="sources">
                <p className="small muted">
                  근거 {t.a.sources.length}건 · 답변의 [1][2]를 누르면 해당 줄이 강조돼요{t.a.trace && " · 유사도는 질문과 자료가 얼마나 가까운지 나타내요"}
                </p>
                <div className="src-list">
                  {t.a.sources.map(({ item, score, chunks }, i) => (
                    <div key={item.activity_id} id={`t${ti}-ref-${i + 1}`} className={`src-wrap ${hl === `t${ti}-ref-${i + 1}` ? "hl" : ""}`}>
                      <SourceRow a={item} refNo={i + 1} score={t.a.trace ? score : undefined} chunks={chunks} onOpen={onOpen} onDraft={onDraft} prefs={t.a.parsed.conditions.prefs} />
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ))}

        {loading && <StepLoader steps={STEPS} current={step} slow={demo === "slow"} />}
        {err && <ErrorBox kind={err.kind} onRetry={() => ask(err.q)} onFallback={() => (location.hash = "#search")} fallbackLabel="일반 검색으로 찾기" />}
      </div>

      <p className="disclosure">
        🔒 <b>AI 고지</b>: 이 AI는 수집된 공공 데이터 근거로만 답하며, 실명·연락처 등 개인정보는 입력하지 마세요.
      </p>

      <Proto>Gemini 3.5 Flash-Lite가 조건을 추출하고 답변해요. Supabase pgvector에서 관련 자료를 찾고, 코드는 답변을 출처와 대조해 확인해요. AI 연결에 실패하면 예비 Groq를 쓰고, 둘 다 실패하면 규칙 검색으로 안내해요.</Proto>
    </section>
  );
}
