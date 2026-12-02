// Closer helpers shared by the On call page and its closer controls (sales
// sprint 2026-12-01). In their own file so the component files only export
// components (Fast Refresh).
import { useCallback, useEffect, useState } from "react";
import { getCurrentUser, isNotLive, salesApi, type Closer } from "@/lib/api";

export const meUsername = () => (getCurrentUser()?.sub || "").toLowerCase();

/** null = loading, "not_live" = the endpoint isn't on the server yet.
 *  Reloads whenever `tick` changes. */
export function useClosers(tick: number) {
  const [closers, setClosers] = useState<Closer[] | null | "not_live">(null);
  const load = useCallback(() => {
    salesApi.closers().then(setClosers).catch((e) => setClosers((c) => (isNotLive(e) ? "not_live" : c === null ? [] : c)));
  }, []);
  useEffect(() => { load(); }, [load, tick]);
  return { closers, reload: load, setClosers };
}
