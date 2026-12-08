import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { getDeepHealth, getMetrics, type DeepHealth, type Metrics, type Slo, type Summary } from "../api";

// 운영 지표: 비기능 요구사항(속도·신뢰성·한도·데이터 신선도)을 목표값과 함께 보여 준다.
// 숫자는 모두 서버의 ai_logs·collect_runs 기록에서 계산한다 (GET /ai/metrics, GET /health/deep).
// 목표값은 docs/ai/NFR.md, backend/app/ai/metrics.py 와 같다.

const PERIODS: [number, string][] = [
  [1, "오늘"],
  [7, "7일"],
  [14, "14일"],
  [30, "30일"],
];

// 오류 코드를 이용자·팀원이 읽을 수 있는 말로 (backend/app/ai/llm.py, guard.py)
const ERROR_MEANING: Record<string, string> = {
  timeout: "AI 응답이 시간 예산(18초) 안에 오지 않음",
  upstream: "AI 서버 오류 또는 연결 실패",
  rate_limit: "AI 회사의 분당 한도에 걸림",
  daily_budget: "우리 서버가 하루 예산을 지키려고 막음 (의도한 보호)",
  not_configured: "서버에 AI 키가 설정되지 않음",
  bad_output: "AI 답변이 비었거나 형식이 틀림",
};

const pct = (v: number | null | undefined, digits = 0) => (v == null ? "–" : `${(v * 100).toFixed(digits)}%`);
const sec = (ms: number | null | undefined) => (ms == null ? "–" : `${(ms / 1000).toFixed(1)}초`);
const shortDate = (iso: string) => `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))}`;
const when = (iso: string | null | undefined) =>
  iso ? `${Number(iso.slice(5, 7))}월 ${Number(iso.slice(8, 10))}일 ${iso.slice(11, 16)}` : "–";

function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) return [0, 1];
  const raw = max / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const ticks: number[] = [];
  for (let v = 0; v <= max + step * 0.001; v += step) ticks.push(Math.round(v * 1000) / 1000);
  if (ticks[ticks.length - 1] < max) ticks.push(ticks[ticks.length - 1] + step);
  return ticks;
}

function useWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(600);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => setWidth(Math.max(260, Math.floor(el.clientWidth)));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

function Verdict({ met }: { met: boolean | null }) {
  if (met == null) return <span className="verdict none">– 자료 없음</span>;
  return met ? <span className="verdict good">✓ 목표 달성</span> : <span className="verdict bad">✕ 목표 미달</span>;
}

function sloValue(s: Slo) {
  if (s.unit === "ms") return sec(s.value);
  if (s.unit === "ratio") return pct(s.value, 1);
  return s.value == null ? "–" : `${s.value.toLocaleString()}건`;
}
function sloTarget(s: Slo) {
  if (s.target == null) return "–";
  if (s.unit === "ms") return `${sec(s.target)} 이하`;
  if (s.unit === "ratio") return `${pct(s.target)} 이상`;
  return `${s.target.toLocaleString()}건 이하`;
}

// ── 차트 공통: 툴팁 ──────────────────────────────────────

type Tip = { x: number; y: number; title: string; rows: [string, string, string?][] } | null;

function Tooltip({ tip, width }: { tip: Tip; width?: number }) {
  if (!tip) return null;
  // 카드 가장자리에서 툴팁이 잘리지 않게 가로 위치를 안쪽으로 당긴다
  const x = width ? Math.min(Math.max(tip.x, 90), width - 90) : tip.x;
  return (
    <div className="viz-tip" style={{ left: x, top: Math.max(tip.y, 40) }} role="status">
      <div className="viz-tip-title">{tip.title}</div>
      {tip.rows.map(([value, label, color]) => (
        <div key={label} className="viz-tip-row">
          {color && <i style={{ background: color }} />}
          <b>{value}</b> <span>{label}</span>
        </div>
      ))}
    </div>
  );
}

function ChartCard({ title, sub, table, children }: { title: string; sub: string; table: React.ReactNode; children: React.ReactNode }) {
  const [asTable, setAsTable] = useState(false);
  return (
    <figure className="viz-card">
      <figcaption>
        <div>
          <h3>{title}</h3>
          <p className="small muted">{sub}</p>
        </div>
        <button className="link small" onClick={() => setAsTable((v) => !v)} aria-pressed={asTable}>
          {asTable ? "차트로 보기" : "표로 보기"}
        </button>
      </figcaption>
      {asTable ? <div className="viz-table">{table}</div> : children}
    </figure>
  );
}

// ── 1. 질문 답변 응답 시간 분포 (한 계열 막대) ───────────────────

function Histogram({ data, targetS }: { data: Metrics["ask_latency_histogram"]; targetS: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [tip, setTip] = useState<Tip>(null);
  const H = 190, top = 14, bottom = 30, left = 34, right = 8;
  const plotW = width - left - right, plotH = H - top - bottom;
  const max = Math.max(1, ...data.map((d) => d.count));
  const ticks = niceTicks(max);
  const yMax = ticks[ticks.length - 1];
  const band = plotW / data.length;
  const barW = Math.min(24, band * 0.6);
  const y = (v: number) => top + plotH - (v / yMax) * plotH;
  const label = (d: (typeof data)[number]) => (d.to_s == null ? `${d.from_s}초 넘음` : `${d.from_s}~${d.to_s}초`);
  const targetIndex = data.findIndex((d) => d.from_s === targetS);
  const total = data.reduce((a, d) => a + d.count, 0);
  return (
    <div ref={ref} className="viz" onPointerLeave={() => setTip(null)}>
      <svg width={width} height={H} role="img" aria-label={`질문 답변 응답 시간 분포, 총 ${total}건`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={left} x2={width - right} y1={y(t)} y2={y(t)} className="grid" />
            <text x={left - 6} y={y(t) + 4} className="tick" textAnchor="end">
              {t}
            </text>
          </g>
        ))}
        {data.map((d, i) => {
          const cx = left + band * i + band / 2;
          const h = (d.count / yMax) * plotH;
          const show = (e: React.PointerEvent | React.FocusEvent) => {
            const box = ref.current!.getBoundingClientRect();
            const px = "clientX" in e ? e.clientX - box.left : cx;
            setTip({ x: px, y: y(d.count) - 8, title: label(d), rows: [[`${d.count}건`, "질문", "var(--series-1)"], [total ? pct(d.count / total) : "–", "전체 중"]] });
          };
          return (
            <g key={i} tabIndex={0} onPointerMove={show} onFocus={show} onBlur={() => setTip(null)} className="hit">
              <rect x={left + band * i} y={top} width={band} height={plotH} fill="transparent" />
              {d.count > 0 && <path d={columnPath(cx - barW / 2, y(d.count), barW, h)} fill="var(--series-1)" className="mark" />}
              <text x={cx} y={H - bottom + 16} className="tick" textAnchor="middle">
                {d.to_s == null ? `${d.from_s}+` : `${d.from_s}–${d.to_s}`}
              </text>
            </g>
          );
        })}
        {targetIndex > 0 && (
          <g>
            <line x1={left + band * targetIndex} x2={left + band * targetIndex} y1={top - 6} y2={top + plotH} className="target" />
            <text x={left + band * targetIndex + 4} y={top + 4} className="target-label">
              목표 {targetS}초
            </text>
          </g>
        )}
        <line x1={left} x2={width - right} y1={top + plotH} y2={top + plotH} className="axis" />
        <text x={width - right} y={H - 2} className="tick" textAnchor="end">
          초
        </text>
      </svg>
      <Tooltip tip={tip} width={width} />
    </div>
  );
}

// 막대: 위쪽(데이터 끝)만 4px 둥글게, 바닥은 각지게
function columnPath(x: number, y: number, w: number, h: number) {
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`;
}

// ── 2. 하루별 p95 추세 (한 계열 선 + 목표선) ────────────────────

function TrendLine({ daily, targetMs }: { daily: Metrics["daily"]; targetMs: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const H = 190, top = 16, bottom = 30, left = 34, right = 44;
  const plotW = width - left - right, plotH = H - top - bottom;
  const values = daily.map((d) => d.latency_ms["/ai/ask"]?.p95 ?? null);
  const max = Math.max(targetMs, ...values.map((v) => v ?? 0)) / 1000;
  const ticks = niceTicks(max);
  const yMax = ticks[ticks.length - 1];
  const x = (i: number) => left + (daily.length === 1 ? plotW / 2 : (plotW * i) / (daily.length - 1));
  const y = (ms: number) => top + plotH - (ms / 1000 / yMax) * plotH;
  // 자료가 없는 날은 선을 끊는다 (지어 이어 붙이지 않음)
  const segments: string[] = [];
  let current = "";
  values.forEach((v, i) => {
    if (v == null) {
      if (current) segments.push(current);
      current = "";
    } else current += `${current ? "L" : "M"}${x(i)},${y(v)} `;
  });
  if (current) segments.push(current);
  const lastIndex = values.map((v, i) => (v == null ? -1 : i)).filter((i) => i >= 0).pop();
  const labelEvery = Math.ceil(daily.length / Math.max(2, Math.floor(plotW / 48)));
  const onMove = (e: React.PointerEvent) => {
    const box = ref.current!.getBoundingClientRect();
    const px = e.clientX - box.left;
    const i = daily.length === 1 ? 0 : Math.round(((px - left) / plotW) * (daily.length - 1));
    setHover(Math.max(0, Math.min(daily.length - 1, i)));
  };
  const h = hover != null ? daily[hover] : null;
  return (
    <div ref={ref} className="viz" onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
      <svg width={width} height={H} role="img" aria-label="하루별 질문 답변 p95 추세">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={left} x2={width - right} y1={top + plotH - (t / yMax) * plotH} y2={top + plotH - (t / yMax) * plotH} className="grid" />
            <text x={left - 6} y={top + plotH - (t / yMax) * plotH + 4} className="tick" textAnchor="end">
              {t}
            </text>
          </g>
        ))}
        <line x1={left} x2={width - right} y1={y(targetMs)} y2={y(targetMs)} className="target" />
        <text x={width - right + 4} y={y(targetMs) + 4} className="target-label">
          목표 {targetMs / 1000}초
        </text>
        {daily.map((d, i) =>
          i % labelEvery === 0 || i === daily.length - 1 ? (
            <text key={d.date} x={x(i)} y={H - bottom + 16} className="tick" textAnchor="middle">
              {shortDate(d.date)}
            </text>
          ) : null,
        )}
        <line x1={left} x2={width - right} y1={top + plotH} y2={top + plotH} className="axis" />
        {segments.map((p) => (
          <path key={p} d={p} className="line" stroke="var(--series-1)" />
        ))}
        {values.map((v, i) =>
          // 끝점과, 앞뒤 날이 비어 선이 안 그려지는 하루짜리 점만 표시한다
          v != null && (i === lastIndex || (values[i - 1] == null && values[i + 1] == null)) ? (
            <circle key={i} cx={x(i)} cy={y(v)} r={4} className="dot" fill="var(--series-1)" />
          ) : null,
        )}
        {lastIndex != null && values[lastIndex] != null && (
          <text x={x(lastIndex) + 8} y={y(values[lastIndex]!) - 8} className="value-label">
            {sec(values[lastIndex])}
          </text>
        )}
        {hover != null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={top} y2={top + plotH} className="crosshair" />
            {values[hover] != null && <circle cx={x(hover)} cy={y(values[hover]!)} r={5} className="dot" fill="var(--series-1)" />}
          </g>
        )}
      </svg>
      {h && (
        <Tooltip
          width={width}
          tip={{
            x: x(hover!),
            y: top,
            title: `${shortDate(h.date)} 질문 답변`,
            rows: [
              [sec(h.latency_ms["/ai/ask"]?.p95), "p95", "var(--series-1)"],
              [sec(h.latency_ms["/ai/ask"]?.p50), "중앙값"],
              [`${h.latency_ms["/ai/ask"]?.count ?? 0}건`, "캐시 아닌 답변"],
            ],
          }}
        />
      )}
    </div>
  );
}

// ── 3. 하루별 요청 구성 (쌓은 막대, 4계열) ──────────────────────

const OUTCOMES: { key: keyof ReturnType<typeof outcome>; label: string; color: string }[] = [
  { key: "live", label: "AI가 새로 답함", color: "var(--series-1)" },
  { key: "cache", label: "캐시로 답함", color: "var(--series-2)" },
  { key: "protected", label: "보호 장치로 막음", color: "var(--series-3)" },
  { key: "failed", label: "실패", color: "var(--series-4)" },
];

function outcome(d: Summary) {
  const cache = Math.round((d.cache_hit_rate ?? 0) * d.requests);
  return {
    live: Math.max(0, d.ok - cache),
    cache,
    protected: d.protected,
    failed: Math.max(0, d.requests - d.ok - d.protected),
  };
}

function StackedDaily({ daily }: { daily: Metrics["daily"] }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [tip, setTip] = useState<Tip>(null);
  const H = 200, top = 12, bottom = 30, left = 34, right = 8;
  const plotW = width - left - right, plotH = H - top - bottom;
  const rows = daily.map((d) => ({ date: d.date, ...outcome(d) }));
  const max = Math.max(1, ...daily.map((d) => d.requests));
  const ticks = niceTicks(max);
  const yMax = ticks[ticks.length - 1];
  const band = plotW / rows.length;
  const barW = Math.min(24, band * 0.6);
  const labelEvery = Math.ceil(rows.length / Math.max(2, Math.floor(plotW / 48)));
  const y = (v: number) => top + plotH - (v / yMax) * plotH;
  return (
    <div ref={ref} className="viz" onPointerLeave={() => setTip(null)}>
      <ul className="legend">
        {OUTCOMES.map((o) => (
          <li key={o.key}>
            <i style={{ background: o.color }} />
            {o.label}
          </li>
        ))}
      </ul>
      <svg width={width} height={H} role="img" aria-label="하루별 AI 요청 구성">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={left} x2={width - right} y1={y(t)} y2={y(t)} className="grid" />
            <text x={left - 6} y={y(t) + 4} className="tick" textAnchor="end">
              {t}
            </text>
          </g>
        ))}
        {rows.map((r, i) => {
          const cx = left + band * i + band / 2;
          let base = 0;
          const parts = OUTCOMES.map((o) => ({ ...o, value: r[o.key] })).filter((p) => p.value > 0);
          const show = (e: React.PointerEvent | React.FocusEvent) => {
            const box = ref.current!.getBoundingClientRect();
            const px = "clientX" in e ? e.clientX - box.left : cx;
            const total = OUTCOMES.reduce((a, o) => a + r[o.key], 0);
            setTip({
              x: px,
              y: y(total) - 8,
              title: `${shortDate(r.date)} · 요청 ${total}건`,
              rows: OUTCOMES.map((o) => [`${r[o.key]}건`, o.label, o.color]),
            });
          };
          return (
            <g key={r.date} tabIndex={0} onPointerMove={show} onFocus={show} onBlur={() => setTip(null)} className="hit">
              <rect x={left + band * i} y={top} width={band} height={plotH} fill="transparent" />
              {parts.map((p, j) => {
                const y0 = y(base), y1 = y(base + p.value);
                base += p.value;
                const gap = j < parts.length - 1 ? 2 : 0; // 위 조각과의 2px 바탕색 틈
                const h = Math.max(0, y0 - y1 - gap);
                return j === parts.length - 1 ? (
                  <path key={p.key} d={columnPath(cx - barW / 2, y1, barW, h)} fill={p.color} className="mark" />
                ) : (
                  <rect key={p.key} x={cx - barW / 2} y={y1 + gap} width={barW} height={h} fill={p.color} className="mark" />
                );
              })}
              {(i % labelEvery === 0 || i === rows.length - 1) && (
                <text x={cx} y={H - bottom + 16} className="tick" textAnchor="middle">
                  {shortDate(r.date)}
                </text>
              )}
            </g>
          );
        })}
        <line x1={left} x2={width - right} y1={top + plotH} y2={top + plotH} className="axis" />
      </svg>
      <Tooltip tip={tip} width={width} />
    </div>
  );
}

// ── 화면 ─────────────────────────────────────────────────

export default function Ops() {
  const [days, setDays] = useState(7);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [health, setHealth] = useState<DeepHealth | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = (period = days) => {
    setLoading(true);
    setError("");
    Promise.allSettled([getMetrics(period), getDeepHealth()]).then(([m, h]) => {
      if (m.status === "fulfilled") setMetrics(m.value);
      if (h.status === "fulfilled") setHealth(h.value);
      if (m.status === "rejected" && h.status === "rejected") setError("서버에 연결하지 못했어요. 서버가 잠들어 있으면 1분쯤 뒤 다시 눌러 주세요.");
      setLoading(false);
    });
  };
  useEffect(() => load(days), [days]); // eslint-disable-line react-hooks/exhaustive-deps

  const o = metrics?.overall;
  const usage = metrics?.usage_today ?? health?.ai?.usage_today ?? null;
  const fresh = health?.data;
  const askSlo = metrics?.slo.find((s) => s.name.startsWith("질문 답변"));
  const targetMs = askSlo?.target ?? 8000;

  return (
    <section className="ops">
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">운영 지표 · 04 · 발표자 보기</p>
          <h1>
            숫자로 보는 <em>믿을 만함</em>
          </h1>
          <p className="lead">
            빠른지, 멈추지 않는지, 무료 한도를 지키는지, 자료가 오늘 것인지. 비기능 목표를 정하고 실제 호출 기록으로 확인해요. 질문 내용은 지표에 쓰지 않아요.
          </p>
        </div>
      </div>

      <div className="ops-filters" role="group" aria-label="기간">
        {PERIODS.map(([d, label]) => (
          <button key={d} className={`chip-ex ${days === d ? "on" : ""}`} aria-pressed={days === d} onClick={() => setDays(d)}>
            {days === d ? "✓ " : ""}
            {label}
          </button>
        ))}
        <button className="link small" onClick={() => load()} disabled={loading}>
          {loading ? "불러오는 중…" : "새로고침"}
        </button>
        {metrics && <span className="small muted">기준 {when(metrics.as_of)}</span>}
      </div>

      {error && !metrics && !health && <div className="banner">{error}</div>}
      {!metrics && !health && !error && (
        <div className="boot" role="status">
          <div className="spinner" />
          <p>운영 기록을 불러오는 중…</p>
        </div>
      )}

      <div className={loading && (metrics || health) ? "ops-body refetch" : "ops-body"}>
        {health && health.warnings.length > 0 && (
          <div className="banner" role="alert">
            <b>설정 경고</b>
            <ul className="warn-list">
              {health.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </div>
        )}

        {metrics && o && (
          <>
            <div className="kpis">
              <div className="kpi">
                <p className="kpi-label">질문 답변 p95 (캐시 제외)</p>
                <p className="kpi-value">{sec(o.latency_ms["/ai/ask"]?.p95)}</p>
                <p className="small muted">
                  목표 {sec(targetMs)} 이하 · 중앙값 {sec(o.latency_ms["/ai/ask"]?.p50)}
                </p>
                <Verdict met={askSlo?.met ?? null} />
              </div>
              <div className="kpi">
                <p className="kpi-label">AI 요청 성공률</p>
                <p className="kpi-value">{pct(o.success_rate, 1)}</p>
                <p className="small muted">보호 장치로 막은 {o.protected}건은 빼고 계산</p>
                <Verdict met={metrics.slo.find((s) => s.unit === "ratio")?.met ?? null} />
              </div>
              <div className="kpi">
                <p className="kpi-label">캐시 적중률</p>
                <p className="kpi-value">{pct(o.cache_hit_rate)}</p>
                <p className="small muted">같은 질문은 외부 AI 0건 · 0초</p>
              </div>
              <div className="kpi">
                <p className="kpi-label">예비 모델 전환</p>
                <p className="kpi-value">{pct(o.fallback_rate, 1)}</p>
                <p className="small muted">주 모델이 멈춰도 답한 비율</p>
              </div>
            </div>

            <div className="ops-grid">
              <div className="meter-card">
                <h3>오늘 AI 사용량 (무료 한도 기준, 추정)</h3>
                {usage && (
                  <>
                    <div
                      className="meter"
                      role="meter"
                      aria-valuemin={0}
                      aria-valuemax={usage.budget}
                      aria-valuenow={usage.used}
                      aria-label={`오늘 사용 ${usage.used}건, 하루 한도 ${usage.budget}건`}
                    >
                      <span className={`meter-fill ${usage.remaining_public === 0 ? "bad" : usage.remaining_public < usage.public_limit * 0.2 ? "warn" : ""}`} style={{ width: `${Math.min(100, (usage.used / usage.budget) * 100)}%` }} />
                      <span className="meter-reserve" style={{ left: `${(usage.public_limit / usage.budget) * 100}%` }} title="여기부터는 발표·운영용으로 남겨 둔 몫" />
                    </div>
                    <p className="small">
                      <b>{usage.used.toLocaleString()}건</b> / 일반 이용자 {usage.public_limit.toLocaleString()}건 · 발표용 예비 {usage.reserve}건
                    </p>
                    <p className="small muted">
                      {when(usage.resets_at)}에 초기화 · 분당 한도로 막은 요청 {metrics.blocked_by_rate_limit_since_start}건(서버 시작 후)
                    </p>
                  </>
                )}
              </div>
              <div className="meter-card">
                <h3>데이터 신선도</h3>
                {fresh ? (
                  <>
                    <div className="meter" role="meter" aria-valuemin={0} aria-valuemax={fresh.stale_after_hours} aria-valuenow={fresh.age_hours ?? 0} aria-label="마지막 수집 후 지난 시간">
                      <span className={`meter-fill ${fresh.stale ? "bad" : ""}`} style={{ width: `${Math.min(100, ((fresh.age_hours ?? 0) / fresh.stale_after_hours) * 100)}%` }} />
                    </div>
                    <p className="small">
                      {fresh.last_collect_at ? (
                        <>
                          마지막 수집 <b>{when(fresh.last_collect_at)}</b> ({fresh.age_hours}시간 전){" "}
                          {fresh.stale ? <span className="verdict bad">✕ {fresh.stale_after_hours}시간 넘음</span> : <span className="verdict good">✓ 최신</span>}
                        </>
                      ) : (
                        "수집 기록이 아직 없어요 (로컬 시연 자료)"
                      )}
                    </p>
                    <ul className="bars">
                      {Object.entries(fresh.ongoing_by_source)
                        .sort((a, b) => b[1] - a[1])
                        .map(([source, n]) => (
                          <li key={source}>
                            <span>{source}</span>
                            <span className="bar-track">
                              <span className="bar-fill" style={{ width: `${(n / Math.max(1, ...Object.values(fresh.ongoing_by_source))) * 100}%` }} />
                            </span>
                            <b>{n}</b>
                          </li>
                        ))}
                    </ul>
                    <p className="small muted">출처별 진행 중 행사 수 · 전체 {fresh.activities.toLocaleString()}건 중 {fresh.ongoing.toLocaleString()}건</p>
                  </>
                ) : (
                  <p className="small muted">상태 확인(/health/deep)을 불러오지 못했어요.</p>
                )}
              </div>
            </div>

            <ChartCard
              title="질문 답변 응답 시간 분포"
              sub={`캐시 아닌 답변 ${o.latency_ms["/ai/ask"]?.count ?? 0}건 · 막대 하나가 시간 구간 하나`}
              table={
                <table>
                  <thead>
                    <tr>
                      <th>응답 시간</th>
                      <th>질문 수</th>
                    </tr>
                  </thead>
                  <tbody>
                    {metrics.ask_latency_histogram.map((b) => (
                      <tr key={b.from_s}>
                        <td>{b.to_s == null ? `${b.from_s}초 넘음` : `${b.from_s}~${b.to_s}초`}</td>
                        <td>{b.count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              }
            >
              <Histogram data={metrics.ask_latency_histogram} targetS={targetMs / 1000} />
            </ChartCard>

            <div className="ops-grid">
              <ChartCard
                title="하루별 질문 답변 p95"
                sub="느린 쪽 5%를 뺀 가장 긴 응답 시간 · 자료 없는 날은 선을 끊음"
                table={
                  <table>
                    <thead>
                      <tr>
                        <th>날짜</th>
                        <th>p95</th>
                        <th>중앙값</th>
                        <th>건수</th>
                      </tr>
                    </thead>
                    <tbody>
                      {metrics.daily.map((d) => (
                        <tr key={d.date}>
                          <td>{shortDate(d.date)}</td>
                          <td>{sec(d.latency_ms["/ai/ask"]?.p95)}</td>
                          <td>{sec(d.latency_ms["/ai/ask"]?.p50)}</td>
                          <td>{d.latency_ms["/ai/ask"]?.count ?? 0}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                }
              >
                <TrendLine daily={metrics.daily} targetMs={targetMs} />
              </ChartCard>
              <ChartCard
                title="하루별 AI 요청 구성"
                sub="검색·질문·모임 초안 요청을 결과별로 나눔"
                table={
                  <table>
                    <thead>
                      <tr>
                        <th>날짜</th>
                        {OUTCOMES.map((x) => (
                          <th key={x.key}>{x.label}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {metrics.daily.map((d) => {
                        const r = outcome(d);
                        return (
                          <tr key={d.date}>
                            <td>{shortDate(d.date)}</td>
                            {OUTCOMES.map((x) => (
                              <td key={x.key}>{r[x.key]}</td>
                            ))}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                }
              >
                <StackedDaily daily={metrics.daily} />
              </ChartCard>
            </div>

            <div className="ops-grid">
              <div className="viz-card">
                <h3>비기능 목표 점검</h3>
                <table className="slo-table">
                  <thead>
                    <tr>
                      <th>목표</th>
                      <th>기준</th>
                      <th>현재</th>
                      <th>판정</th>
                    </tr>
                  </thead>
                  <tbody>
                    {metrics.slo.map((s) => (
                      <tr key={s.name}>
                        <td>{s.name}</td>
                        <td>{sloTarget(s)}</td>
                        <td>{sloValue(s)}</td>
                        <td>
                          <Verdict met={s.met} />
                        </td>
                      </tr>
                    ))}
                    {fresh && (
                      <tr>
                        <td>행사 자료 나이</td>
                        <td>{fresh.stale_after_hours}시간 이내</td>
                        <td>{fresh.age_hours == null ? "–" : `${fresh.age_hours}시간`}</td>
                        <td>
                          <Verdict met={fresh.age_hours == null ? null : !fresh.stale} />
                        </td>
                      </tr>
                    )}
                    {health && (
                      <tr>
                        <td>DB 응답</td>
                        <td>연결됨</td>
                        <td>{health.db.ok ? `${health.db.latency_ms}ms` : health.db.error}</td>
                        <td>
                          <Verdict met={health.db.ok} />
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <div className="viz-card">
                <h3>오류 종류</h3>
                {Object.keys(o.errors).length === 0 ? (
                  <p className="small muted">이 기간에 오류가 없었어요.</p>
                ) : (
                  <table>
                    <thead>
                      <tr>
                        <th>코드</th>
                        <th>뜻</th>
                        <th>건수</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(o.errors)
                        .sort((a, b) => b[1] - a[1])
                        .map(([code, n]) => (
                          <tr key={code}>
                            <td>
                              <code>{code}</code>
                            </td>
                            <td>{ERROR_MEANING[code] ?? "기타 오류"}</td>
                            <td>{n}</td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                )}
                <p className="small muted">
                  평균 토큰 입력 {o.avg_tokens.prompt ?? "–"} · 출력 {o.avg_tokens.completion ?? "–"} · 👍 {o.feedback.up} / 👎 {o.feedback.down}
                </p>
              </div>
            </div>
          </>
        )}
      </div>
    </section>
  );
}
