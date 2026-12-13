import { useEffect, useMemo, useRef, useState } from "react";
import type { Activity, DemoMode } from "../types";
import { aiDraft, fallbackNote } from "../api";
import { useRequestSteps } from "../useRequestSteps";
import { draftMeetup, toLocalInput, wait, type MeetupDraft, type Tone } from "../ai";
import { applyConditions, fmtCost, fmtPeriod } from "../filters";
import { ErrorBox, Proto, StepLoader, type ErrorKind } from "../components";
import { SaveError, createMeetup, createUser, getMe, rememberRoom, roomUrl, saveMe, useMeetups, type CreatedMeetup, type Me } from "../meetups";
import { useShortlist } from "../shortlist";

const STEPS = ["행사 정보 읽기", "모임 초안 쓰기"];
const TONES: [Tone, string][] = [
  ["friendly", "친근하게"],
  ["short", "짧게"],
  ["polite", "정중하게"],
];
type Field = keyof MeetupDraft;
const EMPTY: MeetupDraft = { name: "", meetAt: "", place: "", capacity: 4, intro: "" };

export default function Draft({
  items,
  demo,
  activityId,
  onOpen,
  onSaved,
}: {
  items: Activity[];
  demo: DemoMode;
  activityId: number | null;
  onOpen: (a: Activity) => void;
  onSaved?: () => void;
}) {
  const activity = items.find((a) => a.activity_id === activityId) ?? null;
  const [tone, setTone] = useState<Tone>("friendly");
  const [form, setForm] = useState<MeetupDraft>(EMPTY);
  const [aiFields, setAiFields] = useState<Set<Field>>(new Set());
  const [phase, setPhase] = useState<"loading" | "error" | "edit" | "confirm" | "created">("loading");
  const [step, setStep] = useRequestSteps(phase === "loading" && demo === "normal", STEPS.length);
  const [fallback, setFallback] = useState("");
  const [warnings, setWarnings] = useState<string[]>([]);
  const [err, setErr] = useState<ErrorKind>("rate_limit");
  const [copied, setCopied] = useState(false);
  // 저장: 모임장(이 브라우저에 기억한 이용자), 처음이면 닉네임 입력, 저장 중·오류·저장된 모임
  const [me, setMe] = useState<Me | null>(() => getMe());
  const [nickname, setNickname] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saved, setSaved] = useState<CreatedMeetup | null>(null);
  const run = useRef(0);

  async function generate(t: Tone) {
    if (!activity) return;
    const id = ++run.current;
    const delay = 2000;
    setFallback("");
    setPhase("loading");
    setStep(0);
    if (demo === "slow") await wait(delay);
    if (id !== run.current) return;
    if (demo === "rate_limit" || demo === "server_down") {
      setErr(demo);
      setPhase("error");
      return;
    }
    setStep(1);
    if (demo === "slow") await wait(delay);
    if (id !== run.current) return;
    let draft: MeetupDraft;
    let fields: Field[];
    let usedFallback = "";
    let nextWarnings: string[] = [];
    if (demo === "normal") {
      try {
        const response = await aiDraft(activity.activity_id, t);
        draft = { ...response.draft, meetAt: toLocalInput(new Date(response.draft.meetAt)) };
        fields = response.ai_fields;
        nextWarnings = response.warnings;
      } catch (error) {
        draft = draftMeetup(activity, t);
        fields = ["name", "meetAt", "place", "capacity", "intro"];
        usedFallback = fallbackNote(error);
      }
    } else {
      draft = draftMeetup(activity, t);
      fields = ["name", "meetAt", "place", "capacity", "intro"];
    }
    if (id !== run.current) return;
    setFallback(usedFallback);
    setWarnings(nextWarnings);
    setForm(draft);
    setAiFields(new Set<Field>(fields));
    setPhase("edit");
  }

  useEffect(() => {
    if (activity) generate(tone);
    return () => { run.current++; };
  }, [activityId]);

  if (!activity) return <Picker items={items} />;

  function set<K extends Field>(k: K, v: MeetupDraft[K]) {
    setForm((f) => ({ ...f, [k]: v }));
    setAiFields((s) => {
      const n = new Set(s);
      n.delete(k);
      return n;
    });
  }

  function writeMyself() {
    run.current++;
    setFallback("");
    setWarnings([]);
    setForm({ ...EMPTY, place: activity!.place ?? "" });
    setAiFields(new Set());
    setPhase("edit");
  }

  // 확인 창의 "네, 만들기": 처음이면 닉네임으로 이용자를 만들고, POST /meetups 로 저장한다 (모임장은 자동 참여).
  // 시연 모드(느림·한도·서버 다운)에서는 저장하지 않고 화면 흐름만 보여 준다.
  async function save() {
    if (demo !== "normal") {
      setSaved(null);
      setPhase("created");
      return;
    }
    setSaving(true);
    setSaveError("");
    try {
      let host = me;
      if (!host) {
        const nick = nickname.trim();
        if (!nick) {
          setSaveError("모임장 닉네임을 적어 주세요.");
          return;
        }
        host = await createUser(nick);
        saveMe(host);
        setMe(host);
      }
      const meetup = await createMeetup({
        activity_id: activity!.activity_id,
        host_id: host.user_id,
        name: form.name.trim(),
        meet_at: form.meetAt || null,
        capacity: form.capacity,
        place_name: form.place.trim() || null,
        how: form.intro.trim() || null,
      });
      setSaved(meetup);
      rememberRoom(meetup);
      onSaved?.();
      setPhase("created");
    } catch (error) {
      if (error instanceof SaveError && error.status === 404 && error.message.includes("호스트")) {
        // 기억해 둔 이용자가 서버에 없을 때 (DB를 새로 만든 경우 등): 잊고 닉네임을 다시 받는다
        saveMe(null);
        setMe(null);
        setSaveError("기억해 둔 내 정보를 서버에서 찾지 못했어요. 닉네임을 다시 적어 주세요.");
      } else {
        setSaveError(error instanceof SaveError ? error.message : "모임을 만들지 못했어요. 잠시 뒤 다시 시도해 주세요.");
      }
    } finally {
      setSaving(false);
    }
  }

  // 단톡방에 붙여 넣을 초대 문구
  function inviteText() {
    const link = saved ? `👉 모임방에서 같이 가기: ${roomUrl(saved.meetup_id)}` : "";
    return [`[같이 갈래?] ${form.name}`, `📅 ${form.meetAt.replace("T", " ")}`, `📍 ${form.place}`, `🎫 ${activity!.title}`, `👥 ${form.capacity}명까지`, form.intro, link].filter(Boolean).join("\n");
  }
  function copyInvite() {
    navigator.clipboard?.writeText(inviteText());
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }
  function shareInvite() {
    navigator.share?.({ title: form.name, text: inviteText() }).catch(() => {});
  }

  const problems: string[] = [];
  if (!form.name.trim()) problems.push("모임 이름을 적어 주세요.");
  if (form.name.length > 40) problems.push("모임 이름은 40자까지예요.");
  if (form.capacity < 4 || form.capacity > 20) problems.push("정원은 4~20명이에요.");
  if (!form.meetAt) problems.push("만날 시간을 골라 주세요.");
  const outside =
    form.meetAt && activity.ends_at && new Date(form.meetAt) > new Date(activity.ends_at) ? "만날 시간이 행사가 끝난 뒤예요. 날짜를 확인해 주세요." : null;

  const Badge = ({ k }: { k: Field }) => (aiFields.has(k) ? <span className="badge ai">AI 초안</span> : <span className="badge me">직접 수정</span>);

  return (
    <section>
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">모여볼래? · 03</p>
          <div className="band" />
          <h1>
            AI가 쓰고, <em>내가 정하는</em> 모임
          </h1>
          <p className="strip">Draft by AI, decided by you</p>
          <p className="lead">행사 정보로 모임 이름·시간·소개 초안을 써 줘요. 고칠 곳은 고치고, 마지막 확인은 사람이 해요.</p>
        </div>
      </div>

      <div className="draft-layout">
        <aside className="panel">
          <p className="small muted">고른 행사</p>
          <h3>{activity.title}</h3>
          <p className="meta">📅 {fmtPeriod(activity)}</p>
          <p className="meta">📍 {activity.place ?? "장소 정보 없음"}</p>
          <p className="meta">💳 {fmtCost(activity)}</p>
          <div className="row">
            <button className="link" onClick={() => onOpen(activity)}>
              행사 자세히 보기
            </button>
            <a className="link" href="#draft">
              다른 행사 고르기
            </a>
          </div>
        </aside>

        <div className="panel">
          {phase === "loading" && <StepLoader steps={STEPS} current={step} slow={demo === "slow"} onCancel={writeMyself} />}
          {phase === "error" && <ErrorBox kind={err} onRetry={() => generate(tone)} onFallback={writeMyself} fallbackLabel="빈 양식에 직접 쓰기" />}

          {fallback && (phase === "edit" || phase === "confirm") && <p className="small muted">{fallback}</p>}

          {(phase === "edit" || phase === "confirm") && (
            <>
              {warnings.length > 0 && (
                <ul className="problems" role="alert">
                  {warnings.map((warning, i) => <li key={i}>⚠️ {warning}</li>)}
                </ul>
              )}
              <div className="row tone">
                <span className="small muted">말투 바꿔 다시 쓰기</span>
                {TONES.map(([t, label]) => (
                  <button
                    key={t}
                    className={t === tone ? "chip-ex on" : "chip-ex"}
                    onClick={() => {
                      setTone(t);
                      generate(t);
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <label className="field">
                <span>
                  모임 이름 <Badge k="name" />
                </span>
                <input value={form.name} maxLength={60} onChange={(e) => set("name", e.target.value)} />
              </label>
              <div className="two">
                <label className="field">
                  <span>
                    만날 시간 <Badge k="meetAt" />
                  </span>
                  <input type="datetime-local" value={form.meetAt} onChange={(e) => set("meetAt", e.target.value)} />
                </label>
                <label className="field">
                  <span>
                    정원 <Badge k="capacity" />
                  </span>
                  <input type="number" min={4} max={20} value={form.capacity} onChange={(e) => set("capacity", Number(e.target.value))} />
                </label>
              </div>
              <label className="field">
                <span>
                  모이는 곳 <Badge k="place" />
                </span>
                <input value={form.place} maxLength={120} onChange={(e) => set("place", e.target.value)} />
              </label>
              <label className="field">
                <span>
                  소개 <Badge k="intro" />
                </span>
                <textarea rows={5} value={form.intro} maxLength={500} onChange={(e) => set("intro", e.target.value)} />
              </label>
              {(problems.length > 0 || outside) && (
                <ul className="problems">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                  {outside && <li>{outside}</li>}
                </ul>
              )}
              <p className="small muted">AI는 행사 이름·장소·가격처럼 받은 자료에 있는 사실만 써요. 소개 글의 약속(뒤풀이 등)은 꼭 직접 확인해 주세요.</p>
              <button className="btn" disabled={problems.length > 0} onClick={() => setPhase("confirm")}>
                확인하고 모임 만들기
              </button>
            </>
          )}

          {phase === "created" && (
            <div className="created">
              <div className="state ok-state">
                <div className="state-ico">🎉</div>
                <div>
                  <h3>{saved ? "모임을 만들었어요" : "모임을 만들었어요 (시연)"}</h3>
                  <p>
                    {saved
                      ? `${me?.nickname ?? "내"}님이 모임장으로 참여했어요 (1/${saved.capacity}명). 이제 같이 갈 사람을 불러 볼까요? 아래 초대장을 단톡방에 보내면 돼요. 초대 문구에 모임방 링크가 들어 있어서, 친구가 누르면 바로 모임톡으로 들어와요.`
                      : "이제 같이 갈 사람을 불러 볼까요? 아래 초대장을 단톡방에 보내면 돼요."}
                    <span className="dev-only">
                      {saved
                        ? ` POST /users·POST /meetups 로 모임 #${saved.meetup_id}을 저장했어요. 행사 카드의 모임 수에도 바로 반영돼요.`
                        : " 시연 모드라 저장하지 않았어요. 보통 모드에서는 POST /meetups 로 모임을 만들고 내가 모임장으로 자동 참여해요."}
                    </span>
                  </p>
                </div>
              </div>
              <div className="invite" aria-label="초대장 미리보기">
                {activity.image_url && <img src={activity.image_url} alt="" />}
                <div className="invite-body">
                  <p className="kicker">같이 갈래? · {activity.activity_type}</p>
                  <h3>{form.name}</h3>
                  <dl>
                    <dt>언제</dt>
                    <dd>{form.meetAt.replace("T", " ")}</dd>
                    <dt>어디서</dt>
                    <dd>{form.place}</dd>
                    <dt>무엇을</dt>
                    <dd>{activity.title}</dd>
                    <dt>정원</dt>
                    <dd>{form.capacity}명</dd>
                  </dl>
                </div>
              </div>
              <div className="row">
                {saved && (
                  <a className="btn" href={`#room-${saved.meetup_id}`}>
                    💬 모임방 열기
                  </a>
                )}
                <button className={saved ? "btn-ghost" : "btn"} onClick={copyInvite}>
                  {copied ? "✓ 초대 문구를 복사했어요" : "초대 문구 복사"}
                </button>
                {typeof navigator.share === "function" && (
                  <button className="btn-ghost" onClick={shareInvite}>
                    공유하기
                  </button>
                )}
                {!saved && (
                  <button className="btn-ghost" onClick={() => setPhase("edit")}>
                    다시 고치기
                  </button>
                )}
                <a className="link" href="#search">
                  다른 행사 둘러보기 →
                </a>
              </div>
            </div>
          )}
        </div>
      </div>

      {phase === "confirm" && (
        <div className="modal-bg" role="dialog" aria-modal="true" aria-label="모임 만들기 확인">
          <div className="modal">
            <h3>이대로 만들까요?</h3>
            {warnings.length > 0 && (
              <ul className="problems" role="alert">
                {warnings.map((warning, i) => <li key={i}>⚠️ {warning}</li>)}
              </ul>
            )}
            <dl>
              <dt>이름</dt>
              <dd>{form.name}</dd>
              <dt>시간</dt>
              <dd>{form.meetAt.replace("T", " ")}</dd>
              <dt>장소</dt>
              <dd>{form.place}</dd>
              <dt>정원</dt>
              <dd>{form.capacity}명</dd>
            </dl>
            {aiFields.size > 0 && <p className="ignored">AI가 쓴 내용을 그대로 둔 칸이 {aiFields.size}개 있어요. 한 번 더 읽어 봐 주세요.</p>}
            {demo === "normal" &&
              (me ? (
                <p className="small muted">
                  모임장: <b>{me.nickname}</b>{" "}
                  <button
                    className="link"
                    disabled={saving}
                    onClick={() => {
                      saveMe(null);
                      setMe(null);
                    }}
                  >
                    다른 이름으로
                  </button>
                </p>
              ) : (
                <label className="field">
                  <span>모임장 닉네임</span>
                  <input value={nickname} maxLength={64} onChange={(e) => setNickname(e.target.value)} placeholder="같이 갈래?에서 쓸 이름" />
                  <span className="small muted">처음 한 번만 물어봐요. 이 브라우저에 기억해 둬요.</span>
                </label>
              ))}
            {saveError && (
              <ul className="problems" role="alert">
                <li>{saveError}</li>
              </ul>
            )}
            <div className="row">
              <button className="btn" disabled={saving} onClick={save}>
                {saving ? "만드는 중…" : "네, 만들기"}
              </button>
              <button
                className="btn-ghost"
                disabled={saving}
                onClick={() => {
                  setSaveError("");
                  setPhase("edit");
                }}
              >
                더 고칠래요
              </button>
            </div>
          </div>
        </div>
      )}

      <Proto>초안은 AI가 쓰고(AI가 안 되면 규칙 기반 초안), 사람이 확인해야만 저장해요. 시연 모드에서는 저장하지 않아요.</Proto>
    </section>
  );
}

// 목록 한 줄 끝: 이 행사에 열린 모임 수
function PickMeet({ id }: { id: number }) {
  const ms = useMeetups(id);
  return ms.length ? <span className="pick-meet">모임 {ms.length}개 열림</span> : null;
}

function Picker({ items }: { items: Activity[] }) {
  const [text, setText] = useState("");
  const picks = useShortlist();
  const list = useMemo(() => {
    const open = applyConditions(items, {});
    const t = text.trim();
    const hit = t ? open.filter((a) => a.title.includes(t) || a.place?.includes(t) || a.region?.includes(t)) : open;
    // ♡ 담아 둔 후보를 맨 위로
    const rank = (a: Activity) => (picks.includes(a.activity_id) ? 0 : 1);
    return [...hit].sort((x, y) => rank(x) - rank(y)).slice(0, 20);
  }, [items, text, picks]);
  return (
    <section>
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">모여볼래? · 03</p>
          <div className="band" />
          <h1>
            어떤 행사로 <em>모일까요?</em>
          </h1>
          <p className="lead">검색 결과에서 "모임 만들기"를 눌러도 되고, 여기서 골라도 돼요.</p>
          <div className="searchbar">
            <input value={text} onChange={(e) => setText(e.target.value)} placeholder="행사 이름이나 지역으로 찾기" aria-label="행사 찾기" />
          </div>
        </div>
      </div>
      {list.length === 0 ? (
        <div className="state empty">
          <div className="state-ico">🔍</div>
          <div>
            <h3>‘{text}’와 맞는 행사가 없어요</h3>
            <p>다른 이름이나 구 이름으로 찾아보세요.</p>
          </div>
        </div>
      ) : (
        <ul className="pick">
          {list.map((a) => (
            <li key={a.activity_id}>
              <a href={`#draft-${a.activity_id}`}>
                <span className={`tag t-${a.activity_type}`}>{a.activity_type}</span>
                <b>{a.title}</b>
                <span className="muted small">
                  {a.region} · {fmtPeriod(a)}
                </span>
                {picks.includes(a.activity_id) && <span className="pick-mine">♥ 내 후보</span>}
                <PickMeet id={a.activity_id} />
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
