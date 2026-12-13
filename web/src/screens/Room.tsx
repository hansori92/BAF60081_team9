// 모임방: 모임 정보 + 참여자 + 모임톡.
// 참여하기 전에는 대화를 읽기만 하고, "같이 갈래!"로 들어오면 글을 쓸 수 있다.
// 새 메시지는 방이 열려 있는 동안 5초마다 다시 불러온다 (무료 서버에서도 안정적인 방식. 실시간 연결은 쓰지 않는다).
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { Activity } from "../types";
import { fmtPeriod } from "../filters";
import {
  SaveError,
  createUser,
  fmtMeetAt,
  forgetRoom,
  getMe,
  getMeetup,
  getMyRooms,
  getSeen,
  isEnded,
  joinMeetup,
  leaveMeetup,
  listMembers,
  listTalks,
  makeMoveCode,
  markSeen,
  memberLabel,
  myMeetups,
  readMoveCode,
  rememberRoom,
  roomUrl,
  saveMe,
  sendTalk,
  whoAmI,
  type Me,
  type MeetupFull,
  type Member,
  type MyRoom,
  type Talk,
} from "../meetups";

const POLL_MS = 5000;
const HIDDEN_POLL_MS = 20000; // 다른 탭을 보고 있을 때는 천천히 (탭 제목에 새 메시지 수를 띄우려고 멈추지는 않는다)
const GROUP_GAP_MS = 5 * 60 * 1000; // 같은 사람이 5분 안에 이어 쓰면 이름을 한 번만

function dayKey(s: string) {
  const d = new Date(s);
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

// 날짜 구분선: "오늘" · "어제" · "10월 22일 (수)"
function dayLabel(s: string) {
  const d = new Date(s);
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "오늘";
  if (d.toDateString() === yesterday.toDateString()) return "어제";
  const year = d.getFullYear() !== today.getFullYear() ? `${d.getFullYear()}년 ` : "";
  return `${year}${d.getMonth() + 1}월 ${d.getDate()}일 (${"일월화수목금토"[d.getDay()]})`;
}

// 바로 앞 메시지와 한 덩어리인지: 같은 날, 같은 사람, 5분 안
function sameGroup(a: Talk | undefined, b: Talk | undefined) {
  return Boolean(
    a && b && a.user_id === b.user_id && dayKey(a.created_at) === dayKey(b.created_at) && Math.abs(new Date(b.created_at).getTime() - new Date(a.created_at).getTime()) < GROUP_GAP_MS,
  );
}

function talkTime(s: string) {
  const d = new Date(s);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export default function Room({ meetupId, items, onOpen, onChanged }: { meetupId: number; items: Activity[]; onOpen: (a: Activity) => void; onChanged?: () => void }) {
  const [me, setMe] = useState<Me | null>(() => getMe());
  const [meetup, setMeetup] = useState<MeetupFull | null>(null);
  const [members, setMembers] = useState<Member[] | null>(null);
  const [talks, setTalks] = useState<Talk[]>([]);
  const [loadError, setLoadError] = useState("");
  const [notFound, setNotFound] = useState(false);
  const [nickname, setNickname] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [draft, setDraft] = useState("");
  const [copied, setCopied] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false); // 휴대폰에서 모임 정보 펼침
  const [unseen, setUnseen] = useState(0); // 위를 읽는 동안 아래에 쌓인 새 메시지 수
  const listRef = useRef<HTMLOListElement>(null);
  const lastId = useRef<number | null>(null); // 마지막으로 본 메시지 번호
  const atBottom = useRef(true); // 메시지 목록 맨 아래를 보고 있는지
  const lastPoll = useRef(0);
  const hiddenNew = useRef(0); // 다른 탭을 보는 동안 온 새 메시지 수 (탭 제목에 표시)
  const baseTitle = useRef(document.title);

  const activity = useMemo(() => (meetup ? items.find((a) => a.activity_id === meetup.activity_id) ?? null : null), [items, meetup]);
  const joined = Boolean(me && members?.some((m) => m.user_id === me.user_id));
  const isHost = Boolean(me && meetup && meetup.host_id === me.user_id);
  const full = Boolean(meetup && members && members.length >= meetup.capacity);
  const ended = Boolean(meetup && isEnded(meetup.meet_at));

  // 처음 열 때: 모임 정보·참여자·메시지를 한 번에
  useEffect(() => {
    let alive = true;
    setMeetup(null);
    setMembers(null);
    setTalks([]);
    setLoadError("");
    setNotFound(false);
    setUnseen(0);
    lastId.current = null;
    atBottom.current = true;
    // 보통은 세 개를 한꺼번에 부르고, 서버가 한 번 삐끗하면(잠에서 깨는 중 등) 하나씩 다시 부른다
    const together = () => Promise.all([getMeetup(meetupId), listMembers(meetupId), listTalks(meetupId)]);
    const oneByOne = async () => [await getMeetup(meetupId), await listMembers(meetupId), await listTalks(meetupId)] as const;
    together()
      .catch(oneByOne)
      .then(([m, ps, ts]) => {
        if (!alive) return;
        setMeetup(m);
        setMembers(ps);
        setTalks(ts);
        if (!m) setNotFound(true);
      })
      .catch((error) => {
        if (!alive) return;
        if (error instanceof SaveError && error.status === 404) setNotFound(true);
        else setLoadError(error instanceof SaveError ? error.message : "모임방을 불러오지 못했어요.");
      });
    return () => {
      alive = false;
    };
  }, [meetupId]);

  // 내가 들어간 모임이면 '내 모임' 목록에 기억해 둔다
  useEffect(() => {
    if (meetup && joined) rememberRoom(meetup);
  }, [meetup, joined]);

  // 5초마다 새 메시지·참여자 (화면을 보고 있을 때만)
  useEffect(() => {
    if (!meetup) return;
    let alive = true;
    const tick = () => {
      if (document.hidden && Date.now() - lastPoll.current < HIDDEN_POLL_MS) return;
      lastPoll.current = Date.now();
      Promise.all([listTalks(meetupId), listMembers(meetupId)])
        .then(([ts, ps]) => {
          if (!alive) return;
          setTalks(ts);
          setMembers(ps);
        })
        .catch(() => {
          /* 잠깐 끊겨도 다음 차례에 다시 부른다 */
        });
    };
    const timer = setInterval(tick, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [meetup, meetupId]);

  // 새 메시지가 오면: 맨 아래를 보고 있었거나 내가 보낸 것이면 따라 내려가고,
  // 위에서 예전 메시지를 읽는 중이면 자리를 지키고 '새 메시지 N개 ↓' 버튼만 보여 준다.
  // (목록은 최근 100개라 개수 대신 마지막 메시지 번호로 새 메시지를 센다)
  useEffect(() => {
    if (!talks.length) return;
    const newest = talks[talks.length - 1].message_id;
    const prev = lastId.current;
    lastId.current = newest;
    if (prev === newest) return;
    const el = listRef.current;
    const mineLast = Boolean(me && talks[talks.length - 1].user_id === me.user_id);
    // 다른 탭을 보는 동안 다른 사람이 쓴 메시지는 탭 제목에 "(2) …"로 알린다
    if (prev !== null && document.hidden) {
      hiddenNew.current += talks.filter((t) => t.message_id > prev && t.user_id !== me?.user_id).length;
      if (hiddenNew.current > 0) document.title = `(${hiddenNew.current}) ${baseTitle.current}`;
    }
    if (prev === null || atBottom.current || mineLast) {
      if (el) el.scrollTop = el.scrollHeight;
      setUnseen(0);
      if (!document.hidden) markSeen(meetupId, newest);
    } else {
      const added = talks.filter((t) => t.message_id > prev).length;
      setUnseen((n) => n + added);
    }
  }, [talks, me, meetupId]);

  // 탭으로 돌아오면 제목을 되돌리고, 맨 아래를 보고 있었으면 읽음으로
  useEffect(() => {
    const onVisible = () => {
      if (document.hidden) return;
      hiddenNew.current = 0;
      document.title = baseTitle.current;
      if (atBottom.current && lastId.current) markSeen(meetupId, lastId.current);
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      document.title = baseTitle.current;
    };
  }, [meetupId]);

  function onTalkScroll() {
    const el = listRef.current;
    if (!el) return;
    atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    if (atBottom.current) {
      setUnseen(0);
      if (lastId.current) markSeen(meetupId, lastId.current);
    }
  }

  function toBottom() {
    const el = listRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    atBottom.current = true;
    setUnseen(0);
    if (lastId.current) markSeen(meetupId, lastId.current);
  }

  async function join() {
    if (!meetup) return;
    setBusy(true);
    setActionError("");
    try {
      let user = me;
      if (!user) {
        const nick = nickname.trim();
        if (!nick) {
          setActionError("닉네임을 적어 주세요.");
          return;
        }
        user = await createUser(nick);
        saveMe(user);
        setMe(user);
      }
      await joinMeetup(meetupId, user.user_id);
      setMembers(await listMembers(meetupId));
      rememberRoom(meetup);
      onChanged?.();
    } catch (error) {
      if (error instanceof SaveError && error.status === 404 && error.message.includes("이용자")) {
        // 기억해 둔 내 정보가 서버에 없을 때 (DB를 새로 만든 경우 등): 잊고 닉네임을 다시 받는다
        saveMe(null);
        setMe(null);
        setActionError("기억해 둔 내 정보를 서버에서 찾지 못했어요. 닉네임을 다시 적어 주세요.");
      } else {
        setActionError(error instanceof SaveError ? error.message : "참여하지 못했어요. 잠시 뒤 다시 시도해 주세요.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function leave() {
    if (!me || !meetup) return;
    if (!confirm(`「${meetup.name}」 모임에서 나갈까요? 나가면 메시지를 쓸 수 없어요.`)) return;
    setBusy(true);
    setActionError("");
    try {
      await leaveMeetup(meetupId, me.user_id);
      setMembers(await listMembers(meetupId));
      forgetRoom(meetupId);
      onChanged?.();
    } catch (error) {
      setActionError(error instanceof SaveError ? error.message : "나가지 못했어요. 잠시 뒤 다시 시도해 주세요.");
    } finally {
      setBusy(false);
    }
  }

  // 모임장만: 참여자 내보내기. 내보낸 사람은 이 모임에 다시 들어올 수 없다 (서버가 막는다)
  async function kick(m: Member) {
    if (!me || !meetup || !isHost) return;
    if (!confirm(`${m.nickname ?? "이 참여자"}님을 모임에서 내보낼까요? 내보내면 이 모임에 다시 참여할 수 없어요.`)) return;
    setBusy(true);
    setActionError("");
    try {
      await leaveMeetup(meetupId, m.user_id);
      setMembers(await listMembers(meetupId));
      onChanged?.();
    } catch (error) {
      setActionError(error instanceof SaveError ? error.message : "내보내지 못했어요. 잠시 뒤 다시 시도해 주세요.");
    } finally {
      setBusy(false);
    }
  }

  async function send(e: React.FormEvent) {
    e.preventDefault();
    const body = draft.trim();
    if (!me || !body || busy) return;
    setBusy(true);
    setActionError("");
    try {
      const msg = await sendTalk(meetupId, me.user_id, body);
      setDraft("");
      setTalks((ts) => (ts.some((t) => t.message_id === msg.message_id) ? ts : [...ts, msg]));
    } catch (error) {
      setActionError(error instanceof SaveError ? error.message : "보내지 못했어요. 잠시 뒤 다시 시도해 주세요.");
    } finally {
      setBusy(false);
    }
  }

  function copyLink() {
    navigator.clipboard?.writeText(roomUrl(meetupId));
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  if (loadError) {
    return (
      <section className="room-page">
        <div className="state error" role="alert">
          <div className="state-ico">🔌</div>
          <div>
            <h3>모임방을 불러오지 못했어요</h3>
            <p>{loadError}</p>
            <div className="row">
              <button className="btn" onClick={() => location.reload()}>
                다시 시도
              </button>
              <a className="btn-ghost" href="#rooms">
                내 모임으로
              </a>
            </div>
          </div>
        </div>
      </section>
    );
  }

  if (notFound) {
    return (
      <section className="room-page">
        <div className="state" role="status">
          <div className="state-ico">🔍</div>
          <div>
            <h3>이 모임을 찾지 못했어요</h3>
            <p>모임이 지워졌거나 아주 오래된 모임일 수 있어요. 행사를 찾아 새 모임을 열어 볼까요?</p>
            <div className="row">
              <a className="btn" href="#search">
                행사 찾기
              </a>
              <a className="btn-ghost" href="#rooms">
                내 모임으로
              </a>
            </div>
          </div>
        </div>
      </section>
    );
  }

  if (!meetup || !members) {
    return (
      <div className="boot" role="status">
        <div className="spinner" />
        <p>모임방 여는 중… 서버가 잠들어 있으면 최대 30초 걸려요.</p>
      </div>
    );
  }

  const conditions = [meetup.gender_filter, meetup.age_filter].filter(Boolean).join(" · ");

  return (
    <section className="room-page">
      <p className="room-back">
        <a href="#rooms">← 내 모임</a>
      </p>
      <div className="room">
        <aside className={infoOpen ? "room-info open" : "room-info"}>
          <p className="kicker">
            모임방 · {activity?.activity_type ?? "행사"}
            {ended && <span className="badge ended">끝난 모임</span>}
          </p>
          <h1>{meetup.name}</h1>
          <button type="button" className="room-summary" onClick={() => setInfoOpen((v) => !v)} aria-expanded={infoOpen}>
            <span>
              {fmtMeetAt(meetup.meet_at)} · {meetup.place_name ?? "장소 정하는 중"} · {members.length}/{meetup.capacity}명
            </span>
            <b>{infoOpen ? "접기 ▴" : "자세히 ▾"}</b>
          </button>
          <div className="room-detail">
          <dl className="facts">
            <dt>언제</dt>
            <dd>{fmtMeetAt(meetup.meet_at)}</dd>
            <dt>어디서</dt>
            <dd>{meetup.place_name ?? "정하는 중"}</dd>
            <dt>무엇을</dt>
            <dd>
              {activity ? (
                <button className="title-btn" onClick={() => onOpen(activity)}>
                  {activity.title}
                </button>
              ) : (
                `행사 #${meetup.activity_id}`
              )}
              {activity && <small className="muted"> · {fmtPeriod(activity)}</small>}
            </dd>
            <dt>정원</dt>
            <dd>
              <b>{members.length}</b>/{meetup.capacity}명{full ? " · 마감" : ""}
            </dd>
            {conditions && (
              <>
                <dt>조건</dt>
                <dd>{conditions}</dd>
              </>
            )}
          </dl>
          {meetup.how && <p className="room-how">{meetup.how}</p>}

          <h3 className="room-sub">참여자</h3>
          <ul className="members">
            {members.map((m) => (
              <li key={m.user_id}>
                {memberLabel(m)}
                {m.user_id === meetup.host_id && <span className="badge me">모임장</span>}
                {me?.user_id === m.user_id && <span className="badge ai">나</span>}
                {isHost && m.user_id !== meetup.host_id && (
                  <button className="kick" onClick={() => kick(m)} disabled={busy} aria-label={`${m.nickname ?? "참여자"} 내보내기`}>
                    내보내기
                  </button>
                )}
              </li>
            ))}
          </ul>

          <div className="row">
            <button className="btn-ghost sm" onClick={copyLink}>
              {copied ? "✓ 링크를 복사했어요" : "초대 링크 복사"}
            </button>
            {joined && !isHost && (
              <button className="btn-ghost sm" onClick={leave} disabled={busy}>
                모임 나가기
              </button>
            )}
          </div>
          </div>
        </aside>

        <div className="room-talk">
          <div className="talk-head">
            <h2>모임톡</h2>
            <span className="muted small">5초마다 새 메시지를 불러와요</span>
          </div>
          <p className="talk-safe">처음 만나는 사람과는 사람이 많은 곳에서 만나고, 연락처·계좌번호는 바로 알려 주지 마세요.</p>
          <ol className="talks" ref={listRef} aria-live="polite" onScroll={onTalkScroll}>
            {talks.length === 0 && <li className="talk-empty muted">아직 메시지가 없어요. {joined ? "먼저 인사해 볼까요?" : "참여하면 첫 인사를 남길 수 있어요."}</li>}
            {talks.map((t, i) => {
              const mine = me?.user_id === t.user_id;
              const prev = talks[i - 1];
              const newDay = !prev || dayKey(prev.created_at) !== dayKey(t.created_at);
              const grouped = sameGroup(prev, t); // 앞 메시지에 이어 붙음 → 이름 생략
              const groupEnd = !sameGroup(t, talks[i + 1]); // 덩어리의 마지막 → 시각 표시
              const cls = ["talk", mine && "mine", grouped && "cont"].filter(Boolean).join(" ");
              return (
                <Fragment key={t.message_id}>
                  {newDay && (
                    <li className="talk-day" aria-label={dayLabel(t.created_at)}>
                      <span>{dayLabel(t.created_at)}</span>
                    </li>
                  )}
                  <li className={cls}>
                    {!mine && !grouped && (
                      <b className="talk-who">
                        {t.nickname ?? "이름 없음"}
                        {t.user_id === meetup.host_id && " · 모임장"}
                      </b>
                    )}
                    <p>{t.body}</p>
                    {groupEnd && <time>{talkTime(t.created_at)}</time>}
                  </li>
                </Fragment>
              );
            })}
          </ol>
          {unseen > 0 && (
            <button type="button" className="new-below" onClick={toBottom}>
              새 메시지 {unseen}개 ↓
            </button>
          )}

          {joined ? (
            <form className="talk-form" onSubmit={send}>
              <input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={280} placeholder="메시지 보내기 (280자까지)" aria-label="메시지" />
              <button className="btn" disabled={busy || !draft.trim()}>
                보내기
              </button>
            </form>
          ) : (
            <div className="talk-join">
              {ended ? (
                <div className="talk-ended">
                  <p>
                    <b>이미 끝난 모임이에요.</b> 대화는 읽을 수 있어요.
                  </p>
                  <a className="btn" href={`#draft-${meetup.activity_id}`}>
                    이 행사로 새 모임 열기
                  </a>
                </div>
              ) : full ? (
                <p>
                  <b>정원이 다 찼어요.</b> 대화는 읽을 수 있지만 참여는 어려워요.
                </p>
              ) : (
                <>
                  <p>
                    <b>같이 가고 싶다면?</b> 참여하면 모임톡에 글을 쓸 수 있어요.
                  </p>
                  <div className="talk-form">
                    {!me && <input value={nickname} onChange={(e) => setNickname(e.target.value)} maxLength={20} placeholder="내 닉네임" aria-label="닉네임" />}
                    <button className="btn" onClick={join} disabled={busy}>
                      {busy ? "참여하는 중…" : me ? `${me.nickname}(으)로 같이 갈래!` : "같이 갈래!"}
                    </button>
                  </div>
                </>
              )}
            </div>
          )}
          {actionError && (
            <p className="talk-error" role="alert">
              {actionError}
            </p>
          )}
        </div>
      </div>
    </section>
  );
}

// 내 모임: 내가 만들거나 들어간 모임. 열쇠가 있으면 서버 목록(GET /users/me/meetups)과 합친다 (다른 기기에서도 보이게).
// 다가오는 모임 몇 개는 마지막 메시지와 안 읽은 수를 함께 보여 준다.
const PREVIEW_ROOMS = 8;

type Preview = { last: Talk | null; unread: number };

export function MyRooms({ items }: { items: Activity[] }) {
  const [me, setMe] = useState<Me | null>(() => getMe());
  const [all, setAll] = useState<MyRoom[]>(() => getMyRooms());
  const [previews, setPreviews] = useState<Record<number, Preview>>({});

  // 서버에 있는 내 모임을 이 브라우저 목록에 채워 넣는다 (예전 이용자처럼 열쇠가 없으면 건너뜀)
  useEffect(() => {
    if (!me?.token) return;
    let alive = true;
    myMeetups()
      .then((list) => {
        if (!alive) return;
        [...list].reverse().forEach((m) => rememberRoom(m));
        setAll(getMyRooms());
      })
      .catch(() => {
        /* 서버가 잠들어 있으면 이 브라우저 목록만 보여 준다 */
      });
    return () => {
      alive = false;
    };
  }, [me]);

  // 다가오는 모임은 가까운 순(시간 미정은 그 뒤), 끝난 모임은 맨 아래에 최근 순
  const time = (s: string | null) => (s ? new Date(s).getTime() : Infinity);
  const upcoming = all.filter((r) => !isEnded(r.meet_at)).sort((x, y) => time(x.meet_at) - time(y.meet_at));
  const past = all.filter((r) => isEnded(r.meet_at)).sort((x, y) => time(y.meet_at) - time(x.meet_at));
  const rooms = [...upcoming, ...past];
  const previewIds = upcoming.slice(0, PREVIEW_ROOMS).map((r) => r.meetup_id).join(",");

  // 마지막 메시지·안 읽은 수 (내가 쓴 메시지는 세지 않는다)
  useEffect(() => {
    if (!previewIds) return;
    let alive = true;
    (async () => {
      for (const id of previewIds.split(",").map(Number)) {
        try {
          const ts = await listTalks(id);
          if (!alive) return;
          const seen = getSeen(id);
          const unread = ts.filter((t) => t.message_id > seen && t.user_id !== me?.user_id).length;
          setPreviews((p) => ({ ...p, [id]: { last: ts[ts.length - 1] ?? null, unread } }));
        } catch {
          /* 하나 실패해도 나머지는 계속 */
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, [previewIds, me]);

  return (
    <section className="room-page">
      <div className="hero">
        <div className="hero-card">
          <p className="eyebrow">모임톡</p>
          <div className="band" />
          <h1>
            내 <em>모임</em>
          </h1>
          <p className="lead">{me ? `${me.nickname}님이 만들거나 들어간 모임이에요. 누르면 모임톡이 열려요.` : "모임을 만들거나 들어가면 여기 모여요."}</p>
        </div>
      </div>
      {rooms.length === 0 ? (
        <div className="state" role="status">
          <div className="state-ico">💬</div>
          <div>
            <h3>아직 들어간 모임이 없어요</h3>
            <p>행사를 찾아 자세히 보기에서 열린 모임에 들어가거나, 새 모임을 열어 보세요.</p>
            <div className="row">
              <a className="btn" href="#search">
                행사 찾기
              </a>
              <a className="btn-ghost" href="#draft">
                모임 열기
              </a>
            </div>
          </div>
        </div>
      ) : (
        <ul className="my-rooms">
          {rooms.map((r) => {
            const a = items.find((x) => x.activity_id === r.activity_id);
            const done = isEnded(r.meet_at);
            const pv = previews[r.meetup_id];
            return (
              <li key={r.meetup_id} className={done ? "ended" : undefined}>
                <a href={`#room-${r.meetup_id}`}>
                  <small>{a ? `${a.activity_type} · ${a.title}` : `행사 #${r.activity_id}`}</small>
                  <b>
                    {r.name}
                    {pv && pv.unread > 0 && <span className="unread" aria-label={`안 읽은 메시지 ${pv.unread}개`}>{pv.unread > 99 ? "99+" : pv.unread}</span>}
                  </b>
                  <span>
                    {fmtMeetAt(r.meet_at)}
                    {done && " · 끝난 모임"}
                  </span>
                  {pv?.last && (
                    <span className="last-talk">
                      <b>{pv.last.user_id === me?.user_id ? "나" : pv.last.nickname ?? "이름 없음"}</b> {pv.last.body}
                    </span>
                  )}
                  <em>{done ? "지난 대화 보기 →" : "모임톡 →"}</em>
                </a>
              </li>
            );
          })}
        </ul>
      )}
      <MoveDevice me={me} onMoved={(m) => setMe(m)} />
    </section>
  );
}

// 다른 기기로 옮기기: 이 기기의 닉네임(열쇠 포함)을 코드로 보여 주고, 다른 기기에서 그 코드를 붙여 넣으면 같은 닉네임으로 쓴다
function MoveDevice({ me, onMoved }: { me: Me | null; onMoved: (m: Me) => void }) {
  const [show, setShow] = useState(false);
  const [copied, setCopied] = useState(false);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const myCode = me ? makeMoveCode(me) : null;

  function copy() {
    if (!myCode) return;
    navigator.clipboard?.writeText(myCode);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  async function load(e: React.FormEvent) {
    e.preventDefault();
    const parsed = readMoveCode(code);
    if (!parsed) {
      setMsg({ ok: false, text: "코드 모양이 아니에요. GACHI- 로 시작하는 글자를 통째로 붙여 넣어 주세요." });
      return;
    }
    if (me && me.user_id !== parsed.user_id && !confirm(`지금 이 기기는 ${me.nickname}(으)로 쓰고 있어요. ${parsed.nickname}(으)로 바꿀까요?`)) return;
    setBusy(true);
    setMsg(null);
    try {
      const server = await whoAmI(parsed.token!);
      if (server.user_id !== parsed.user_id) throw new SaveError(401, "코드가 맞지 않아요.");
      const moved: Me = { user_id: server.user_id, nickname: server.nickname, token: parsed.token };
      saveMe(moved);
      onMoved(moved);
      setCode("");
      setMsg({ ok: true, text: `이제 이 기기에서도 ${moved.nickname}(으)로 쓸 수 있어요. 내 모임을 불러오는 중이에요.` });
    } catch (error) {
      setMsg({ ok: false, text: error instanceof SaveError ? error.message : "확인하지 못했어요. 잠시 뒤 다시 시도해 주세요." });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="move-device">
      <h3>다른 기기에서 쓰기</h3>
      {me && myCode ? (
        <div>
          <p className="small muted">
            폰에서 만든 닉네임을 노트북에서도 쓰고 싶다면, 이 코드를 복사해서 다른 기기의 이 화면에 붙여 넣으세요.
          </p>
          {show ? (
            <>
              <p className="move-warn small">⚠️ 이 코드를 가진 사람은 {me.nickname}님 이름으로 글을 쓸 수 있어요. 내 기기끼리만 옮기고 남에게 보내지 마세요.</p>
              <div className="talk-form move-code">
                <input readOnly value={myCode} aria-label="옮기기 코드" onFocus={(e) => e.currentTarget.select()} />
                <button className="btn" type="button" onClick={copy}>
                  {copied ? "✓ 복사했어요" : "복사"}
                </button>
              </div>
            </>
          ) : (
            <button className="btn-ghost sm" type="button" onClick={() => setShow(true)}>
              옮기기 코드 보기
            </button>
          )}
        </div>
      ) : me ? (
        <p className="small muted">{me.nickname}님은 옮기기 기능이 생기기 전에 만든 닉네임이라 다른 기기로 옮길 수 없어요.</p>
      ) : null}
      <form className="talk-form move-load" onSubmit={load}>
        <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="다른 기기에서 받은 코드 (GACHI-…)" aria-label="옮기기 코드 붙여 넣기" />
        <button className="btn-ghost" disabled={busy || !code.trim()}>
          {busy ? "확인 중…" : "불러오기"}
        </button>
      </form>
      {msg && (
        <p className={msg.ok ? "move-ok small" : "talk-error"} role={msg.ok ? "status" : "alert"}>
          {msg.text}
        </p>
      )}
    </div>
  );
}
