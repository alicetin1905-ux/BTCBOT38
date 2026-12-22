import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type Answer, follow, type Link, type Socket, Store } from "./store";

const answer = (section: string, version: string, data: unknown = null): Answer => ({
  section, version, status: "OK", generated_at: "", as_of: null, missing: [], data,
});
const rest = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

describe("Store", () => {
  it("replaces a section, so the same news twice shows nothing twice", async () => {
    let trades = ["a"];
    const get = vi.fn(async () => answer("trading", String(trades.length), trades));
    const s = new Store(get);
    s.watch("trading");
    await rest();
    trades = ["a", "b"];
    for (let i = 0; i < 5; i++) s.changed({ trading: "2" });
    await rest();
    s.changed({ trading: "2" });
    await rest();
    expect(s.entry("trading").answer?.data).toEqual(["a", "b"]);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("fetches only what is on the screen", async () => {
    const get = vi.fn(async (p: string) => answer(p.split("/").pop() ?? "", "1"));
    const s = new Store(get);
    const stop = s.watch("market");
    await rest();
    s.changed({ market: "1", memory: "9" });
    await rest();
    expect(get.mock.calls).toEqual([["/api/v1/dashboard/market"]]);
    stop();
    s.changed({ market: "2" });
    await rest();
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("asks once for two panels, and per coin where that matters", async () => {
    const get = vi.fn(async () => answer("btc", "1"));
    const s = new Store(get);
    s.watch("btc?symbol=ETHUSDT");
    s.watch("btc?symbol=ETHUSDT");
    s.watch("btc?symbol=SOLUSDT");
    await rest();
    expect(get).toHaveBeenCalledTimes(2);
    s.changed({ btc: "2" });
    await rest();
    expect(get).toHaveBeenCalledTimes(4);
  });

  it("keeps the last answer after a failure, says so, and tries again", async () => {
    let down = false;
    const get = vi.fn(async () => {
      if (down) throw new Error("no connection");
      return answer("risk", down ? "2" : "1", "old");
    });
    const s = new Store(get, 3000);
    s.watch("risk");
    await rest();
    down = true;
    s.changed({ risk: "2" });
    await rest();
    expect(s.entry("risk")).toMatchObject({ failed: "no connection", answer: { data: "old" } });
    down = false;
    await vi.advanceTimersByTimeAsync(3000);
    expect(s.entry("risk").failed).toBeNull();
  });

  it("asks again when something changed during the request", async () => {
    const waiting: ((a: Answer) => void)[] = [];
    const get = vi.fn(() => new Promise<Answer>((ok) => void waiting.push(ok)));
    const s = new Store(get);
    s.watch("risk");
    s.changed({ risk: "2" });
    waiting.shift()?.(answer("risk", "1"));
    await rest();
    await rest();
    expect(get).toHaveBeenCalledTimes(2);
    waiting.shift()?.(answer("risk", "2"));
    await rest();
    expect(s.entry("risk").answer?.version).toBe("2");
    expect(waiting).toHaveLength(0);
  });
});

class Line implements Socket {
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: unknown) => void) | null = null;
  closed = false;
  close() { this.closed = true; }
  say(versions: Record<string, string>) { this.onmessage?.({ data: JSON.stringify({ versions }) }); }
}

describe("follow", () => {
  const start = () => {
    const lines: Line[] = [];
    const links: Link["state"][] = [];
    const news: Record<string, string>[] = [];
    const stop = follow(
      () => { const l = new Line(); lines.push(l); return l; },
      (v) => void news.push(v),
      (l) => void links.push(l.state),
    );
    return { lines, links, news, stop };
  };

  it("is live only after the server spoke, and lost after silence", async () => {
    const f = start();
    expect(f.links).toEqual(["connecting"]);
    f.lines[0]?.say({ market: "1" });
    f.lines[0]?.say({});
    expect(f.links.at(-1)).toBe("live");
    expect(f.news).toEqual([{ market: "1" }]);
    await vi.advanceTimersByTimeAsync(24_999);
    expect(f.links.at(-1)).toBe("live");
    await vi.advanceTimersByTimeAsync(1);
    expect(f.links.at(-1)).toBe("lost");
    expect(f.lines[0]?.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(f.lines).toHaveLength(2);
    f.lines[1]?.say({});
    expect(f.links.at(-1)).toBe("live");
    f.stop();
  });

  it("waits longer after every failure, and stops when asked", async () => {
    const f = start();
    for (const wait of [1000, 2000, 4000, 8000, 15_000, 15_000]) {
      const n = f.lines.length;
      f.lines.at(-1)?.onclose?.(null);
      await vi.advanceTimersByTimeAsync(wait - 1);
      expect(f.lines).toHaveLength(n);
      await vi.advanceTimersByTimeAsync(1);
      expect(f.lines).toHaveLength(n + 1);
    }
    f.stop();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(f.lines).toHaveLength(7);
  });
});
