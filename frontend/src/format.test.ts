import { afterEach, describe, expect, it } from "vitest";
import { ticks } from "./charts";
import { format, listed, sentence, setZone, when, words } from "./format";

describe("format", () => {
  it("never turns something unknown into a number", () => {
    for (const v of [null, undefined, "", "abc", Number.NaN, Infinity]) expect(format(v, "usdt")).toBe("not known");
  });
  it("keeps the precision of prices", () => {
    expect(format("44886.30", "price")).toBe("44,886.3");
    expect(format("0.04709", "price")).toBe("0.04709");
    expect(format("107", "price")).toBe("107");
    expect(format("100.2050", "price")).toBe("100.205");
  });
  it("shows money, shares and rates", () => {
    expect(format("1997.5679", "usdt")).toBe("1,997.57");
    expect(format("-19.1", "usdt", true)).toBe("-19.10");
    expect(format("19.1", "usdt", true)).toBe("+19.10");
    expect(format("0.0001", "rate", true)).toBe("+0.0100%");
    expect(format(0.4567, "share")).toBe("45.7%");
    expect(format(0.000123456)).toBe("0.0001235");
  });
  it("has no minus zero and no plus zero", () => {
    expect(format("-0.0001", "usdt", true)).toBe("0.00");
    expect(format(0, "r", true)).toBe("0.00 R");
  });
});

describe("words", () => {
  it("reads like text", () => {
    expect(words("NO_TRADE")).toBe("No trade");
    expect(words("risk_per_trade_pct")).toBe("Risk per trade (%)");
    expect(words("LIQUIDITY_SMC")).toBe("Liquidity SMC");
    expect(words("realised_pnl")).toBe("Realised PnL");
    expect(sentence("BTC has no trend_x")).toBe("BTC has no trend_x");
  });
});

describe("when", () => {
  afterEach(() => setZone("UTC"));
  it("uses the reporting timezone, not that of the computer", () => {
    setZone("Europe/Brussels");
    expect(when("2026-12-21T23:30:00+00:00", "full")).toBe("22 Dec 2026 00:30");
    expect(when("2026-07-01T22:00:05Z", "time")).toBe("00:00:05");
    expect(when(null)).toBe("not known");
    expect(when("nonsense")).toBe("not known");
  });
});

describe("listed", () => {
  it("puts numbered entries in their order", () => {
    expect(listed({ "10": "c", "2": "b", "1": "a" })).toEqual(["a", "b", "c"]);
    expect(listed(null)).toEqual([]);
  });
});

describe("ticks", () => {
  it("covers all values with different labels, also for a flat line", () => {
    for (const [low, high] of [[0, 1], [1.25, 1.25], [0, 0], [-3, 7], [44_500, 46_010], [0.0688, 0.0691]] as const) {
      const t = ticks(low, high);
      expect(t[0]).toBeLessThanOrEqual(low);
      expect(t[t.length - 1]).toBeGreaterThanOrEqual(high);
      expect(new Set(t).size).toBe(t.length);
      expect(t.length).toBeGreaterThan(1);
      expect(t.length).toBeLessThan(8);
    }
  });
});
