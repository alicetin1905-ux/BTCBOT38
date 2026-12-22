// One copy of every section. A new answer replaces the old one completely, so nothing
// can appear twice. The stream only says which sections changed.

export type Status = "OK" | "PARTIAL" | "STALE" | "EMPTY" | "ERROR";

export interface Answer<T = unknown> {
  section: string;
  version: string;
  status: Status;
  generated_at: string;
  as_of: string | null;
  missing: string[];
  data: T | null;
}

export interface Entry {
  answer: Answer | null;
  failed: string | null; // the last request failed: the answer is an older one
}

export type Get = (path: string) => Promise<unknown>;

const NONE: Entry = { answer: null, failed: null };

export class Store {
  private entries = new Map<string, Entry>();
  private versions: Record<string, string> = {};
  private watched = new Map<string, number>();
  private busy = new Set<string>();
  private listeners = new Set<() => void>();
  private retry = new Map<string, ReturnType<typeof setTimeout>>();

  constructor(private get: Get, private wait = 3000) {}

  subscribe = (f: () => void) => {
    this.listeners.add(f);
    return () => void this.listeners.delete(f);
  };

  entry = (key: string): Entry => this.entries.get(key) ?? NONE;

  /** A panel is on the screen. Sections that nobody looks at are not fetched. */
  watch(key: string): () => void {
    this.watched.set(key, (this.watched.get(key) ?? 0) + 1);
    void this.refresh(key);
    return () => {
      const n = (this.watched.get(key) ?? 1) - 1;
      if (n > 0) this.watched.set(key, n);
      else this.watched.delete(key);
    };
  }

  changed(versions: Record<string, string>): void {
    this.versions = { ...this.versions, ...versions };
    for (const key of this.watched.keys()) void this.refresh(key);
  }

  private behind(key: string): boolean {
    const e = this.entry(key);
    const wanted = this.versions[section(key)];
    return !e.answer || e.failed !== null || (wanted !== undefined && e.answer.version !== wanted);
  }

  private async refresh(key: string): Promise<void> {
    if (this.busy.has(key) || this.retry.has(key) || !this.behind(key)) return;
    this.busy.add(key);
    const before = this.versions[section(key)];
    let failed: string | null = null;
    let answer = this.entry(key).answer;
    try {
      answer = (await this.get(`/api/v1/dashboard/${key}`)) as Answer;
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e);
    }
    this.busy.delete(key);
    this.entries.set(key, { answer, failed });
    for (const f of this.listeners) f();
    // Something changed while we were asking, or the request failed: once more, but not at once.
    if (failed !== null || this.versions[section(key)] !== before) {
      this.retry.set(key, setTimeout(() => {
        this.retry.delete(key);
        if (this.watched.has(key)) void this.refresh(key);
      }, failed !== null ? this.wait : 0));
    }
  }
}

export const section = (key: string) => key.split("?")[0] ?? key;

export interface Link {
  state: "connecting" | "live" | "lost";
  since: number | null; // the last sign of life
}

export interface Socket {
  // Method form: a browser WebSocket and the one of the tests both fit.
  onmessage: { bivariance(e: { data: unknown }): void }["bivariance"] | null;
  onclose: { bivariance(e: unknown): void }["bivariance"] | null;
  close(): void;
}

/** Keeps the stream open. Silence of 25 seconds counts as lost: the server speaks every 10. */
export function follow(
  open: () => Socket,
  versions: (v: Record<string, string>) => void,
  link: (l: Link) => void,
  silence = 25_000,
): () => void {
  let socket: Socket | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let tries = 0;
  let stopped = false;
  let last: number | null = null;

  const lost = () => {
    if (socket) {
      socket.onclose = null;
      socket.onmessage = null;
      socket.close();
      socket = null;
    }
    if (stopped) return;
    link({ state: "lost", since: last });
    clearTimeout(timer);
    timer = setTimeout(start, Math.min(1000 * 2 ** tries++, 15_000));
  };
  const start = () => {
    clearTimeout(timer);
    timer = setTimeout(lost, silence);
    socket = open();
    socket.onclose = lost;
    socket.onmessage = (e) => {
      clearTimeout(timer);
      timer = setTimeout(lost, silence);
      tries = 0;
      last = Date.now();
      const body = JSON.parse(String(e.data)) as { versions: Record<string, string> };
      link({ state: "live", since: last });
      if (Object.keys(body.versions).length > 0) versions(body.versions);
    };
  };
  link({ state: "connecting", since: null });
  start();
  return () => {
    stopped = true;
    clearTimeout(timer);
    lost();
  };
}
