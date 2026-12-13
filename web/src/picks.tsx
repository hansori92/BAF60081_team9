// "같이 갈래?" 후보 흐름 (서버 없이 화면만으로 동작)
//   ♡ 담기 → 아래 후보 바구니 → 비교하기 → 친구에게 링크 보내기(#pick-1-2-3)
//   → 친구가 링크를 열어 "나는 이거!" → 답장 보내기 → 고른 행사로 모임 초안
import { useContext, useEffect, useMemo, useRef, useState } from "react";
import type { Activity } from "./types";
import { deadline, fmtAge, fmtCost, fmtPeriod, fmtRuntime } from "./filters";
import { DeadlineBadge, Postcard } from "./components";
import { MeetupContext, useMeetups } from "./meetups";
import { WIN_LABEL, compare, type Verdict, type WinKey } from "./compare";
import { MAX_PICKS, addPicks, clearPicks, pickHash, pickUrl, removePick, shareText, useShortlist } from "./shortlist";

function Mini({ a }: { a: Activity }) {
  const [ok, setOk] = useState(Boolean(a.image_url));
  return (
    <span className="mini-poster">
      {ok && a.image_url ? <img src={a.image_url} alt="" onError={() => setOk(false)} /> : <Postcard seed={a.activity_id} />}
    </span>
  );
}

function Poster({ a }: { a: Activity }) {
  const [ok, setOk] = useState(Boolean(a.image_url));
  return (
    <div className="cmp-poster">
      {ok && a.image_url ? <img src={a.image_url} alt="" onError={() => setOk(false)} /> : <Postcard seed={a.activity_id} a={a} />}
    </div>
  );
}

function resolve(items: Activity[], ids: number[]) {
  const byId = new Map(items.map((a) => [a.activity_id, a]));
  const found = ids.map((id) => byId.get(id)).filter((a): a is Activity => Boolean(a));
  return { found, missing: ids.length - found.length };
}

// 공유 결과를 잠깐 보여 주는 한 줄
function useToast(): [string, (m: string) => void] {
  const [msg, setMsg] = useState("");
  const t = useRef<number>();
  return [
    msg,
    (m) => {
      setMsg(m);
      clearTimeout(t.current);
      t.current = window.setTimeout(() => setMsg(""), 2600);
    },
  ];
}

function shareMsg(r: "shared" | "copied" | "failed") {
  return r === "copied" ? "링크를 복사했어요. 단톡방에 붙여 넣어 주세요." : r === "shared" ? "보냈어요!" : "이 화면에서는 공유가 막혀 있어요. 비교 창의 '친구 화면 미리 보기'로 확인해 보세요.";
}

async function askFriends(list: Activity[]) {
  const names = list.map((a, i) => `${i + 1}. ${a.title}`).join("\n");
  return shareText("같이 갈래?", `같이 갈래? 🙌 이번에 갈 후보 ${list.length}개 골라 봤어. 하나만 골라 줘!\n${names}`, pickUrl(list.map((a) => a.activity_id)));
}

// ── 화면 아래 후보 바구니 ─────────────────────────────────
export function PickTray({ items, onDraft, onOpen }: { items: Activity[]; onDraft: (a: Activity) => void; onOpen: (a: Activity) => void }) {
  const ids = useShortlist();
  const { found } = useMemo(() => resolve(items, ids), [items, ids]);
  const [open, setOpen] = useState(false);
  const [toast, show] = useToast();
  const [bump, setBump] = useState(false);
  const prev = useRef(ids.length);
  useEffect(() => {
    if (ids.length > prev.current) {
      setBump(true);
      const t = setTimeout(() => setBump(false), 450);
      prev.current = ids.length;
      return () => clearTimeout(t);
    }
    prev.current = ids.length;
  }, [ids.length]);
  useEffect(() => {
    if (!found.length) setOpen(false);
  }, [found.length]);
  useEffect(() => {
    document.body.classList.toggle("has-tray", found.length > 0);
    return () => document.body.classList.remove("has-tray");
  }, [found.length]);

  // 담은 후보 중 오늘·내일 끝나는 것이 있으면 바구니에 먼저 알려 준다
  const urgent = found.find((a) => deadline(a)?.level === "hot");
  if (!found.length) return null;
  return (
    <>
      <div className={`tray${bump ? " bump" : ""}`} role="region" aria-label="같이 갈 후보">
        <button className="tray-main" onClick={() => setOpen(true)} aria-label={`후보 ${found.length}개 비교하기`}>
          <span className="tray-posters">
            {found.slice(0, 3).map((a) => (
              <Mini key={a.activity_id} a={a} />
            ))}
          </span>
          <span className="tray-text">
            <b>같이 갈 후보 {found.length}</b>
            {urgent ? (
              <small className="tray-urgent">⌛ ‘{urgent.title}’ {deadline(urgent)!.text}!</small>
            ) : (
              <small>{found.length < 2 ? "하나 더 담으면 비교할 수 있어요" : "눌러서 나란히 비교"}</small>
            )}
          </span>
        </button>
        <button className="btn tray-share" onClick={async () => show(shareMsg(await askFriends(found)))}>
          친구에게 묻기
        </button>
        {toast && (
          <span className="tray-toast" role="status">
            {toast}
          </span>
        )}
      </div>
      {open && <CompareSheet list={found} onClose={() => setOpen(false)} onDraft={onDraft} onOpen={onOpen} onShare={async () => show(shareMsg(await askFriends(found)))} />}
    </>
  );
}

// ── 나란히 비교 ─────────────────────────────────────────
function MeetCell({ a }: { a: Activity }) {
  const ms = useMeetups(a.activity_id);
  if (!ms.length) return <span className="muted">아직 없음 · 첫 모임 열기 좋아요</span>;
  const people = ms.reduce((n, m) => n + m.participant_count, 0);
  return (
    <b className="ok-text">
      모임 {ms.length}개 · {people}명 참여 중
    </b>
  );
}

// [칸 이름, 값, 이 칸에서 이기면 강조할 배지]
const ROWS: [string, (a: Activity) => React.ReactNode, WinKey?][] = [
  ["기간", (a) => (
    <>
      {fmtPeriod(a)} <DeadlineBadge a={a} />
    </>
  )],
  ["장소", (a) => a.place ?? "정보 없음"],
  ["가격", (a) => fmtCost(a), "cheap"],
  ["관람", (a) => fmtAge(a) ?? "정보 없음", "kid"],
  ["시간", (a) => fmtRuntime(a) ?? "정보 없음", "short"],
  ["모임", (a) => <MeetCell a={a} />, "meet"],
];

// 배지가 없어도 빈 줄을 그린다 (후보끼리 줄 높이를 맞추려고)
function WinChips({ keys }: { keys: WinKey[] }) {
  return (
    <p className="win-chips">
      {keys.map((k) => (
        <span key={k} className={`win-chip w-${k}`}>
          {WIN_LABEL[k]}
        </span>
      ))}
    </p>
  );
}

function Summary({ v }: { v: Verdict }) {
  if (!v.summary) return null;
  return (
    <p className="cmp-summary" role="status">
      <b>한눈에</b> {v.summary}
    </p>
  );
}

function CompareSheet({ list, onClose, onDraft, onOpen, onShare }: { list: Activity[]; onClose: () => void; onDraft: (a: Activity) => void; onOpen: (a: Activity) => void; onShare: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const meetIndex = useContext(MeetupContext);
  const v = useMemo(() => compare(list, meetIndex), [list, meetIndex]);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, []);
  return (
    <div className="sheet-bg" onClick={onClose}>
      <div className="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-head">
          <div>
            <p className="eyebrow">후보 {list.length} / {MAX_PICKS}</p>
            <h2 id="sheet-title">
              어디로 <em>같이 갈래?</em>
            </h2>
          </div>
          <button ref={closeRef} className="drawer-close static" onClick={onClose} aria-label="닫기">
            ✕
          </button>
        </div>
        <Summary v={v} />
        <div className="cmp" style={{ ["--n" as string]: list.length }}>
          {list.map((a) => (
            <article key={a.activity_id} className="cmp-col">
              <button className="cmp-x" onClick={() => removePick(a.activity_id)} aria-label={`${a.title} 후보에서 빼기`}>
                ✕
              </button>
              <button className="thumb-btn" onClick={() => onOpen(a)} aria-label={`${a.title} 자세히 보기`}>
                <Poster a={a} />
              </button>
              <p className="kicker">
                {a.activity_type}
                {a.region ? ` · ${a.region}` : ""}
              </p>
              <h3>{a.title}</h3>
              <WinChips keys={v.wins.get(a.activity_id) ?? []} />
              <dl>
                {ROWS.map(([k, f, win]) => (
                  <div key={k} className={win && v.wins.get(a.activity_id)?.includes(win) ? "win" : ""}>
                    <dt>{k}</dt>
                    <dd>{f(a)}</dd>
                  </div>
                ))}
              </dl>
              <button className="btn sm" onClick={() => onDraft(a)}>
                이걸로 모임 만들기
              </button>
            </article>
          ))}
        </div>
        <div className="sheet-foot">
          <button className="btn" onClick={onShare}>
            친구에게 <span className="hide-sm">"같이 갈래?"&nbsp;</span>보내기
          </button>
          {/* 링크를 받은 친구가 보게 될 화면을 여기서 바로 열어 본다 (시연용으로도 쓴다) */}
          <a className="btn-ghost" href={pickHash(list.map((a) => a.activity_id))} onClick={onClose}>
            <span className="hide-sm">친구 화면&nbsp;</span>미리 보기 →
          </a>
          <button className="btn-ghost" onClick={clearPicks}>
            <span className="hide-sm">후보&nbsp;</span>비우기
          </button>
          <p className="small muted">링크에는 행사 번호만 담겨요. 이름·연락처는 서버에 저장하지 않아요.</p>
        </div>
      </div>
    </div>
  );
}

// ── 친구가 보낸 링크(#pick-1-2-3)를 열었을 때 ─────────────────
export function PickScreen({ items, ids, onDraft, onOpen }: { items: Activity[]; ids: number[]; onDraft: (a: Activity) => void; onOpen: (a: Activity) => void }) {
  const { found, missing } = useMemo(() => resolve(items, ids), [items, ids]);
  const meetIndex = useContext(MeetupContext);
  const v = useMemo(() => compare(found, meetIndex), [found, meetIndex]);
  const [chosen, setChosen] = useState<Activity | null>(null);
  const [toast, show] = useToast();
  const [saved, setSaved] = useState(false);
  const single = found.length === 1;

  async function reply(a: Activity) {
    const r = await shareText("같이 갈래?", `나는 ‘${a.title}’ 좋아! (${fmtPeriod(a)}${a.place ? ` · ${a.place}` : ""}) 같이 가자 🙌`, pickUrl([a.activity_id]));
    show(shareMsg(r));
  }

  return (
    <section className="pickscreen">
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">{single ? "친구의 답장" : "친구가 보낸 후보"}</p>
          <h1>
            {single ? (
              <>
                여기로 <em>같이 갈래?</em>
              </>
            ) : (
              <>
                하나만 <em>골라 줘!</em>
              </>
            )}
          </h1>
          <p className="lead">
            {single
              ? "친구가 이 행사를 골랐어요. 마음에 들면 바로 모임을 열어 날짜·장소를 정해 보세요."
              : `친구가 같이 갈 후보 ${found.length}개를 보냈어요. 가고 싶은 곳을 누르고 답장을 보내 주세요.`}
          </p>
        </div>
      </div>
      {missing > 0 && <p className="ignored">끝났거나 찾을 수 없는 행사 {missing}개는 뺐어요.</p>}
      {found.length > 1 && <Summary v={v} />}
      {found.length === 0 ? (
        <div className="state empty">
          <div className="state-ico">🗓️</div>
          <div>
            <h3>링크에 담긴 행사를 찾지 못했어요</h3>
            <p>이미 끝난 행사일 수 있어요. 대신 이번 주 행사를 둘러보세요.</p>
            <div className="row">
              <a className="btn" href="#search">
                행사 둘러보기
              </a>
            </div>
          </div>
        </div>
      ) : (
        <div className="vote" style={{ ["--n" as string]: found.length }}>
          {found.map((a) => {
            const on = chosen?.activity_id === a.activity_id;
            return (
              <article key={a.activity_id} className={`vote-card${on ? " on" : ""}${chosen && !on ? " dim" : ""}`}>
                <button className="thumb-btn" onClick={() => onOpen(a)} aria-label={`${a.title} 자세히 보기`}>
                  <Poster a={a} />
                </button>
                <p className="kicker">
                  {a.activity_type}
                  {a.region ? ` · ${a.region}` : ""}
                </p>
                <h3>{a.title}</h3>
                <WinChips keys={v.wins.get(a.activity_id) ?? []} />
                <p className="meta">
                  <DeadlineBadge a={a} /> {fmtPeriod(a)} · {fmtCost(a)}
                  <br />
                  {a.place ?? "장소 정보 없음"}
                </p>
                {single ? (
                  <button className="btn" onClick={() => onDraft(a)}>
                    이걸로 모임 만들기
                  </button>
                ) : (
                  <button className={on ? "btn" : "btn-ghost"} onClick={() => setChosen(on ? null : a)} aria-pressed={on}>
                    {on ? "✓ 나는 이거!" : "나는 이거!"}
                  </button>
                )}
              </article>
            );
          })}
        </div>
      )}
      {chosen && (
        <div className="reply" role="status">
          <p>
            <b>‘{chosen.title}’</b>을(를) 골랐어요. 친구에게 알려 줄까요?
          </p>
          <div className="row">
            <button className="btn" onClick={() => reply(chosen)}>
              답장 보내기
            </button>
            <button className="btn-ghost" onClick={() => onDraft(chosen)}>
              내가 바로 모임 열기
            </button>
          </div>
        </div>
      )}
      {found.length > 0 && (
        <p className="small muted pick-foot">
          <button
            className="link"
            onClick={() => {
              addPicks(found.map((a) => a.activity_id));
              setSaved(true);
            }}
            disabled={saved}
          >
            {saved ? "내 후보에 담았어요 ✓" : "이 후보들을 내 후보 바구니에 담기"}
          </button>{" "}
          · <a href="#search">다른 행사 둘러보기</a>
        </p>
      )}
      {toast && (
        <p className="tray-toast fixed" role="status">
          {toast}
        </p>
      )}
    </section>
  );
}
