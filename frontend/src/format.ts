// Formatting only. Every number on the screen was calculated by the backend.

export type Raw = string | number | null | undefined;
export type Kind = "usdt" | "price" | "pct" | "share" | "r" | "bps" | "rate" | "num" | "int" | "score";

export const NOT_KNOWN = "not known";

const group = (x: number, low: number, high: number) =>
  x.toLocaleString("en-GB", { minimumFractionDigits: low, maximumFractionDigits: high });

/** Prices keep the precision they came with; small numbers keep their digits. */
function price(raw: string | number, x: number): string {
  const digits = String(raw).match(/^-?\d+\.(\d+)$/)?.[1]?.replace(/0+$/, "").length ?? 0;
  return group(x, Math.min(digits, 2), Math.min(Math.max(digits, 0), 8));
}

export function format(raw: Raw, kind: Kind = "num", sign = false): string {
  if (raw === null || raw === undefined || raw === "") return NOT_KNOWN;
  const x = Number(raw);
  if (!Number.isFinite(x)) return NOT_KNOWN;
  const text = {
    usdt: () => group(x, 2, 2),
    price: () => price(raw, x),
    pct: () => `${group(x, 2, 2)}%`,
    share: () => `${group(x * 100, 1, 1)}%`,
    r: () => `${group(x, 2, 2)} R`,
    rate: () => `${group(x * 100, 4, 4)}%`,
    bps: () => `${group(x, 2, 2)} bps`,
    score: () => group(x, 0, 1),
    int: () => group(x, 0, 0),
    num: () => (Math.abs(x) >= 100 ? group(x, 0, 2) : String(Number(x.toPrecision(4)))),
  }[kind]();
  const zero = !/[1-9]/.test(text);
  if (zero) return text.replace("-", "");
  return sign && x > 0 ? `+${text}` : text;
}

/** "HIGH_RISK" and "risk_per_trade_pct" as people write them. */
export function words(key: string): string {
  let text = key.replace(/_pct$/, "").replace(/_/g, " ").replace(/\bbps\b/, "(bps)");
  if (key.endsWith("_pct")) text += " (%)";
  const shout = /^[A-Z0-9 ]+$/.test(text);
  text = shout ? text.toLowerCase() : text;
  text = text
    .replace(/\b(ok|gdp|pce|cpi|fomc|btc|pnl|smc|fvg|ai|atr|rsi|cvd|ema|macd|vwap|usdt|rest)\b/gi, (w) =>
      w.toLowerCase() === "pnl" ? "PnL" : w.toUpperCase(),
    );
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Text that the backend wrote for people: only the first letter changes. */
export const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

export const TIMEFRAMES: Record<string, string> = { "5": "5M", "15": "15M", "30": "30M", "60": "1H", "240": "4H" };

let zone = "UTC";
export const setZone = (z: string) => void (zone = z);
export const getZone = () => zone;

export function when(iso: string | null | undefined, style: "time" | "short" | "full" = "short"): string {
  if (!iso) return NOT_KNOWN;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return NOT_KNOWN;
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: zone, year: "numeric", month: "short", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(d).map((p) => [p.type, p.value]),
  );
  const clock = `${parts.hour}:${parts.minute}`;
  if (style === "time") return `${clock}:${parts.second}`;
  if (style === "full") return `${parts.day} ${parts.month} ${parts.year} ${clock}`;
  return `${parts.day} ${parts.month} ${clock}`;
}

/** A list that arrived as {"1": a, "2": b}, the form in which snapshots are stored. */
export function listed<T>(x: T[] | Record<string, T> | null | undefined): T[] {
  if (!x) return [];
  return Array.isArray(x) ? x : Object.keys(x).sort((a, b) => Number(a) - Number(b)).map((k) => x[k] as T);
}
