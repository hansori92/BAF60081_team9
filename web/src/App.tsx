import { useEffect, useState } from "react";
import type { Activity, DemoMode } from "./types";
import { loadActivities, type LoadResult } from "./data";
import Search from "./screens/Search";
import Ask from "./screens/Ask";
import Draft from "./screens/Draft";
import Ops from "./screens/Ops";
import Room, { MyRooms } from "./screens/Room";
import { capturePriorityToken, getDeepHealth, type Freshness } from "./api";
import { DetailPanel } from "./components";
import { MeetupContext, loadMeetups, type MeetupIndex } from "./meetups";
import { PickScreen, PickTray } from "./picks";

// [주소, 탭 이름, 탭 아래 회색 설명]. 이름은 서비스 이름 「같이 갈래?」 말투에 맞춘다.
// 주소(#search·#ask·#draft)는 시연 링크·공유 링크가 깨지지 않게 그대로 둔다.
const TABS: [string, string, string][] = [
  ["search", "찾아볼래?", "조건·취향으로 행사 찾기"],
  ["ask", "물어볼래?", "AI가 근거와 함께 답해요"],
  ["draft", "모여볼래?", "AI 초안으로 모임 열기"],
  ["rooms", "얘기해볼래?", "내 모임에서 모임톡"],
];
// 발표자 보기를 켜면 나오는 탭. 주소(#ops)로는 언제든 열 수 있다.
const PRESENTER_TABS: [string, string, string][] = [["ops", "운영 지표", "사용량·속도·자료 신선도"]];

// 이 시각 표시는 '오늘 자료인가?'를 이용자가 스스로 판단하게 돕는다 (자료 신뢰성).
function freshnessText(f: Freshness) {
  const t = f.last_collect_at!;
  return `${Number(t.slice(5, 7))}월 ${Number(t.slice(8, 10))}일 ${t.slice(11, 16)}`;
}

const EXT_LINKS: [string, string, string][] = [
  ["https://baf60081team9-frontend.vercel.app/final.html", "팀 발표 페이지", "팀 기말 발표 자료"],
  ["https://baf60081team9-frontend.vercel.app/stats.html", "데이터 분석", "공공 데이터·KOPIS 통계·품질 분석 페이지"],
  ["https://baf60081-team9-1.onrender.com/docs", "Swagger API", "FastAPI 백엔드 Swagger UI (/docs)"],
  ["https://baf60081team9-frontend.vercel.app/", "기존 서비스", "선행 과목 전체 서비스 홈"],
];

const DEMO_OPTS: [DemoMode, string][] = [
  ["normal", "정상"],
  ["slow", "느린 응답"],
  ["rate_limit", "요청 한도 초과 (429)"],
  ["server_down", "서버 연결 실패"],
  ["empty", "결과 없음"],
  ["unsure", "AI 확신 낮음"],
];

// 공유 페이지(Artifact)는 '#이름' 모양의 주소만 넘겨 주므로 '#draft-172'처럼 쓴다. 예전 모양 '#/draft?id=172'도 읽는다
// 친구에게 보낸 후보 링크는 '#pick-12-34-56' (행사 번호만 담는다)
function readHash(): { tab: string; id: number | null; ids?: number[] } {
  const h = location.hash.replace(/^#\/?/, "");
  const m = h.match(/^draft(?:-(\d+)|\?id=(\d+))?$/);
  if (m) return { tab: "draft", id: m[1] || m[2] ? Number(m[1] ?? m[2]) : null };
  // 모임방 초대 링크는 '#room-12'
  const r = h.match(/^room-(\d+)$/);
  if (r) return { tab: "room", id: Number(r[1]) };
  const p = h.match(/^pick-(\d+(?:-\d+){0,4})$/);
  if (p) return { tab: "pick", id: null, ids: p[1].split("-").map(Number) };
  const tab = h.split("?")[0];
  return { tab: [...TABS, ...PRESENTER_TABS].some(([k]) => k === tab) ? tab : "search", id: null };
}

export default function App() {
  // '#priority=값'으로 연 경우 토큰만 저장하고 주소에서 지운 뒤 화면을 고른다 (api.ts).
  const [route, setRoute] = useState(() => {
    capturePriorityToken();
    return readHash();
  });
  const [fresh, setFresh] = useState<Freshness | null>(null);
  useEffect(() => {
    getDeepHealth().then((h) => setFresh(h.data ?? null), () => setFresh(null));
  }, []);
  const [data, setData] = useState<LoadResult | null>(null);
  const [demo, setDemo] = useState<DemoMode>("normal");
  const [panelOpen, setPanelOpen] = useState(false);
  const [detail, setDetail] = useState<Activity | null>(null);
  const [meetups, setMeetups] = useState<MeetupIndex>(new Map());
  useEffect(() => {
    loadMeetups().then(setMeetups);
  }, []);
  // 발표자 보기: JSON·Trace·유사도 같은 발표용 설명은 이걸 켤 때만 보인다 (다음에 열어도 유지)
  const [presenter, setPresenter] = useState(() => localStorage.getItem("presenter") === "1");
  useEffect(() => localStorage.setItem("presenter", presenter ? "1" : "0"), [presenter]);

  useEffect(() => {
    const onHash = () => {
      setRoute(readHash());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const reload = () => {
    setData(null);
    loadActivities().then(setData);
  };
  useEffect(reload, []);

  const toDraft = (a: Activity) => {
    setDetail(null);
    location.hash = `#draft-${a.activity_id}`;
  };
  const open = (a: Activity) => setDetail(a);
  const refreshMeetups = () => {
    loadMeetups().then(setMeetups);
  };

  return (
    <MeetupContext.Provider value={meetups}>
    <div className={presenter ? "app presenter" : "app"}>
      <div className="util">
        <nav className="util-in quick-links" aria-label="프로젝트 바로가기">
          {EXT_LINKS.map(([href, label, title]) => (
            <a key={href} href={href} target="_blank" rel="noreferrer" title={title} className="ext-pill">
              {label} ↗
            </a>
          ))}
        </nav>
      </div>
      <header className="top">
        <div className="top-in">
          <a className="brand" href="#search">
            <b>같이 갈래?</b>
            <small>근거로 답하는 AI</small>
          </a>
          <nav className="tabs" aria-label="AI 주요 기능 화면">
            {[...TABS, ...(presenter || route.tab === "ops" ? PRESENTER_TABS : [])].map(([k, label, sub]) => (
              <a key={k} href={`#${k}`} className={route.tab === k || (k === "rooms" && route.tab === "room") ? "on" : ""} aria-current={route.tab === k ? "page" : undefined}>
                <span className="tab-name">{label}</span>
                <small className="tab-sub">{sub}</small>
              </a>
            ))}
          </nav>
        </div>
      </header>

      <main className="wrap">
        {demo !== "normal" && <p className="badge warn" role="status">시연 모드(모의 응답)</p>}
        {data && !data.live && (
          <div className="banner">
            실시간 서버에 연결하지 못해 저장본({data.savedAt})으로 보여 주고 있어요.
            <button className="link" onClick={reload}>
              다시 연결
            </button>
          </div>
        )}
        {data?.live && fresh?.stale && (
          <div className="banner" role="alert">
            행사 정보가 {fresh.age_hours}시간 전에 마지막으로 수집됐어요. 매일 수집이 멈췄을 수 있으니 일정은 각 행사 안내에서 꼭 확인해 주세요.
          </div>
        )}
        {data?.live && fresh?.last_collect_at && !fresh.stale && route.tab !== "ops" && (
          <p className="freshness">
            행사 정보 기준 <b>{freshnessText(fresh)}</b> 공공 API 수집 · 진행 중 {fresh.ongoing.toLocaleString()}건
          </p>
        )}
        {route.tab === "ops" ? (
          <Ops />
        ) : route.tab === "search" ? (
          <Search items={data?.items ?? []} loading={!data} demo={demo} onDraft={toDraft} onOpen={open} />
        ) : !data ? (
          <div className="boot" role="status">
            <div className="spinner" />
            <p>공공 데이터 불러오는 중… 서버가 잠들어 있으면 최대 15초 걸려요.</p>
          </div>
        ) : route.tab === "room" && route.id ? (
          <Room key={route.id} meetupId={route.id} items={data.items} onOpen={open} onChanged={refreshMeetups} />
        ) : route.tab === "rooms" ? (
          <MyRooms items={data.items} />
        ) : route.tab === "pick" ? (
          <PickScreen items={data.items} ids={route.ids ?? []} onDraft={toDraft} onOpen={open} />
        ) : route.tab === "ask" ? (
          <Ask items={data.items} demo={demo} onDraft={toDraft} onOpen={open} />
        ) : (
          <Draft key={route.id ?? "pick"} items={data.items} demo={demo} activityId={route.id} onOpen={open} onSaved={refreshMeetups} />
        )}
      </main>

      <footer className="foot">
        <div className="foot-links">
          {EXT_LINKS.map(([href, label]) => (
            <a key={href} href={href} target="_blank" rel="noreferrer">
              {label} ↗
            </a>
          ))}
          <a href="https://github.com/jeehoshin/BAF60081_team9" target="_blank" rel="noreferrer">
            GitHub 저장소 ↗
          </a>
        </div>
        <div>
          데이터 출처: KOPIS 공연예술통합전산망((재)예술경영지원센터) · 한국관광공사 TourAPI · 한국문화정보원 한눈에보는문화정보 · BAF60086 1조 같이 갈래?
        </div>
      </footer>

      <div className={`demo ${panelOpen ? "open" : ""} ${demo !== "normal" ? "active" : ""}`}>
        <button className="demo-toggle" onClick={() => setPanelOpen((v) => !v)} aria-expanded={panelOpen} aria-label="시연 상태" title="시연 상태 (발표용)">
          <span aria-hidden="true">🎬</span>
          <span className="demo-label">시연 상태{demo !== "normal" ? ` · ${DEMO_OPTS.find(([k]) => k === demo)?.[1]}` : ""}</span>
        </button>
        {panelOpen && (
          <div className="demo-body">
            <p className="small muted">발표용: 다음 AI 요청에 이 상태를 강제로 보여 줘요.</p>
            <label className="presenter-toggle">
              <input type="checkbox" checked={presenter} onChange={(e) => setPresenter(e.target.checked)} /> 발표자 보기 (JSON·Trace·유사도 표시)
            </label>
            {DEMO_OPTS.map(([k, label]) => (
              <label key={k}>
                <input type="radio" name="demo" checked={demo === k} onChange={() => setDemo(k)} /> {label}
              </label>
            ))}
          </div>
        )}
      </div>
      {data && route.tab !== "ops" && route.tab !== "pick" && route.tab !== "room" && <PickTray items={data.items} onDraft={toDraft} onOpen={open} />}
      {detail && <DetailPanel a={detail} onClose={() => setDetail(null)} onDraft={toDraft} />}
    </div>
    </MeetupContext.Provider>
  );
}
