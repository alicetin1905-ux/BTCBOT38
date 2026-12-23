import { Component, type ComponentType, type ReactNode, StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { type Info, InfoContext, get, store, useSection } from "./api";
import { setZone, when } from "./format";
import { AiTrial } from "./pages/AiTrial";
import { Analysis } from "./pages/Analysis";
import { Committee } from "./pages/Committee";
import { Events } from "./pages/Events";
import { Memory } from "./pages/Memory";
import { Overview } from "./pages/Overview";
import { Reports } from "./pages/Reports";
import { Scanner } from "./pages/Scanner";
import { Strategies } from "./pages/Strategies";
import { System } from "./pages/System";
import { Trading } from "./pages/Trading";
import { type Link, follow } from "./store";
import "./style.css";
import type { System as Health } from "./types";
import { Badge } from "./ui";

const PAGES: Record<string, [string, ComponentType]> = {
  overview: ["Overview", Overview],
  scanner: ["Scanner", Scanner],
  trial: ["AI trial", AiTrial],
  committee: ["AI committee", Committee],
  strategies: ["Strategies", Strategies],
  trading: ["Trading and risk", Trading],
  analysis: ["Analysis", Analysis],
  events: ["News and events", Events],
  memory: ["Memory", Memory],
  reports: ["Reports", Reports],
  system: ["System", System],
};

function usePage(): string {
  const read = () => location.hash.replace(/^#\/?/, "") || "overview";
  const [page, set] = useState(read);
  useEffect(() => {
    const go = () => { set(read()); scrollTo(0, 0); };
    addEventListener("hashchange", go);
    return () => removeEventListener("hashchange", go);
  }, []);
  return page in PAGES ? page : "overview";
}

/** One broken screen must not take the others with it. */
class Guard extends Component<{ children: ReactNode }, { error: string | null }> {
  override state = { error: null as string | null };
  static getDerivedStateFromError(e: unknown) { return { error: e instanceof Error ? e.message : String(e) }; }
  override render() {
    return this.state.error
      ? <section className="panel wide"><p className="problem" role="alert">This screen failed: {this.state.error}</p></section>
      : this.props.children;
  }
}

function Lights({ link }: { link: Link }) {
  const health = useSection<Health>("system").answer;
  const d = health?.data;
  return (
    <div className="lights">
      <span data-link={link.state}>
        {link.state === "live" ? <Badge tone="good">Live updates</Badge>
          : link.state === "lost" ? <Badge tone="bad">No connection</Badge> : <Badge>Connecting</Badge>}
      </span>
      {d && link.state === "live" ? <a href="#/system">{d.entries_allowed ? <Badge tone="good">New positions allowed</Badge> : <Badge tone="bad">New positions blocked</Badge>}</a> : null}
    </div>
  );
}

function App() {
  const page = usePage();
  const [link, setLink] = useState<Link>({ state: "connecting", since: null });
  const [info, setInfo] = useState<Info | null>(null);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let done = false;
    const ask = () => void get("/api/v1/dashboard").then(
      (x) => { if (!done) { const i = x as Info; setZone(i.timezone); setInfo(i); } },
      () => { if (!done) timer = setTimeout(ask, 3000); },
    );
    ask();
    const stop = follow(
      () => new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/v1/stream`),
      (v) => store.changed(v), setLink,
    );
    return () => { done = true; clearTimeout(timer); stop(); };
  }, []);
  const [name, Page] = PAGES[page] as [string, ComponentType];
  useEffect(() => { document.title = `${name}, BTCBOT paper trading`; }, [name]);
  return (
    <>
      <div className="top">
        <div className="bar">
          <strong className="brand">BTCBOT</strong>
          <span className="paper">PAPER TRADING ONLY<small>simulated money, no real orders</small></span>
          <Lights link={link} />
        </div>
        <nav aria-label="Screens">
          {Object.entries(PAGES).map(([k, [text]]) => <a key={k} href={`#/${k}`} aria-current={k === page ? "page" : undefined}>{text}</a>)}
        </nav>
      </div>
      {link.state === "lost" ? (
        <p className="problem banner" role="alert">
          The connection with the backend is lost{link.since ? <>. Everything below is from {when(new Date(link.since).toISOString(), "time")} or earlier</> : null}. Trying again.
        </p>
      ) : null}
      <main>
        <h1>{name}</h1>
        {info ? <InfoContext.Provider value={info}><Guard key={page}><Page /></Guard></InfoContext.Provider>
          : <p className="empty">Waiting for the backend</p>}
      </main>
      <footer>Times in {info?.timezone ?? "UTC"}. Every value comes from the backend. A simulated result is no promise about a real one.</footer>
    </>
  );
}

createRoot(document.getElementById("root") as HTMLElement).render(<StrictMode><App /></StrictMode>);
