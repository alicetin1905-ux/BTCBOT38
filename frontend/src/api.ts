import { createContext, useCallback, useContext, useEffect, useState, useSyncExternalStore } from "react";
import { type Answer, type Entry, Store } from "./store";

export async function get(path: string): Promise<unknown> {
  const r = await fetch(path, { cache: "no-store" });
  const body = (await r.json().catch(() => null)) as { status?: string; detail?: string } | null;
  // A section that failed says so itself, with the reason.
  if (r.ok || body?.status === "ERROR") return body;
  throw new Error(body?.detail ?? `the server answered ${r.status}`);
}

export const store = new Store(get);

export function useSection<T>(name: string, symbol?: string): Omit<Entry, "answer"> & { answer: Answer<T> | null } {
  const key = symbol ? `${name}?symbol=${symbol}` : name;
  useEffect(() => store.watch(key), [key]);
  const read = useCallback(() => store.entry(key), [key]);
  return useSyncExternalStore(store.subscribe, read) as { answer: Answer<T> | null; failed: string | null };
}

/** Something that never changes once it is stored: one decision, one report, one position. */
export function useOne<T>(path: string | null, version = ""): { data: T | null; failed: string | null } {
  const [found, set] = useState<{ path: string; data: T | null; failed: string | null } | null>(null);
  useEffect(() => {
    if (!path) return;
    let old = false;
    get(path).then(
      (data) => old || set({ path, data: data as T, failed: null }),
      (e: Error) => old || set({ path, data: null, failed: e.message }),
    );
    return () => void (old = true);
  }, [path, version]);
  return found && found.path === path ? found : { data: null, failed: null };
}

export interface Info {
  coins: string[];
  timezone: string;
}
export const InfoContext = createContext<Info>({ coins: [], timezone: "UTC" });
export const useInfo = () => useContext(InfoContext);
