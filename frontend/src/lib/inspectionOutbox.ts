// Property inspection ticks and "Submit" that wait on the phone until they
// get through (Alan, 2026-12-14: a cleaner on a weak signal ticked roof,
// driveway and front path, the photos sat on "sending", and the boxes and the
// Submit needed signal too). Like the photo queue: saved here first, sent in
// the background, tried again when the signal comes back or the app opens.
// A Submit waits until that job's inspection photos are all up, then goes by
// itself, so the cleaner can tap it and leave.
//
// Kept in localStorage (small JSON). Where that's blocked it lives in memory.
import { propertyCareApi, type PcCrewState } from "@/lib/api";
import { onQueue, pending } from "@/lib/photoQueue";

export type InspectionBody = { services?: string[]; no_extra?: boolean; cant_reason?: string };
type Entry = { body?: InspectionBody; rev: number; submit?: boolean };

const KEY = "sterling-pc-outbox";
const CACHE = "sterling-pc-state:";
let memory: Record<string, Entry> = {};

function read(): Record<string, Entry> {
  try { return JSON.parse(localStorage.getItem(KEY) || "{}") as Record<string, Entry>; }
  catch { return memory; }
}
function write(all: Record<string, Entry>) {
  memory = all;
  try { localStorage.setItem(KEY, JSON.stringify(all)); } catch { /* memory only */ }
}
function change(leadId: string, fn: (e: Entry) => Entry | null) {
  const all = read();
  const next = fn(all[leadId] || { rev: 0 });
  if (next && (next.body || next.submit)) all[leadId] = next;
  else delete all[leadId];
  write(all);
}

/** The last state the server sent, so the boxes still show with no signal. */
export function cacheState(leadId: string, st: PcCrewState) {
  try { localStorage.setItem(CACHE + leadId, JSON.stringify(st)); } catch { /* fine */ }
}
export function cachedState(leadId: string): PcCrewState | null {
  try { return JSON.parse(localStorage.getItem(CACHE + leadId) || "null") as PcCrewState | null; }
  catch { return null; }
}

/** What's still waiting on the phone for this job. */
export function waiting(leadId: string): { body?: InspectionBody; submit: boolean } {
  const e = read()[leadId];
  return { body: e?.body, submit: !!e?.submit };
}

/** The same rules the server applies to a save, so the screen can show it now. */
export function applyBody(st: PcCrewState, b?: InspectionBody): PcCrewState {
  if (!b) return st;
  const next = { ...st };
  if (b.services !== undefined) {
    next.picked = st.services.map((s) => s.key).filter((k) => b.services!.includes(k));
    if (next.picked.length) next.no_extra = false;
  }
  if (b.no_extra !== undefined) {
    next.no_extra = b.no_extra;
    if (b.no_extra) next.picked = [];
  }
  if (b.cant_reason !== undefined) next.cant_reason = b.cant_reason.trim();
  return next;
}

// ── Listeners: the inspection box redraws ───────────────────────────────
export type OutboxEvent =
  | { kind: "state"; leadId: string; st: PcCrewState }
  | { kind: "submitted"; leadId: string; st: PcCrewState }
  | { kind: "error"; leadId: string; message: string }
  | { kind: "changed"; leadId: string };
const listeners = new Set<(e: OutboxEvent) => void>();
export function onOutbox(fn: (e: OutboxEvent) => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}
const emit = (e: OutboxEvent) => listeners.forEach((fn) => { try { fn(e); } catch { /* a screen gone */ } });

export function queueSave(leadId: string, body: InspectionBody) {
  // A later tick replaces an earlier one: the server gets the latest boxes.
  change(leadId, (e) => ({ ...e, rev: e.rev + 1, body: { ...e.body, ...body } }));
  emit({ kind: "changed", leadId });
  flush();
}
export function queueSubmit(leadId: string) {
  change(leadId, (e) => ({ ...e, submit: true }));
  emit({ kind: "changed", leadId });
  flush();
}

// No signal, or signed out for a moment: keep it and try later.
const noSignal = (e: unknown) => e instanceof TypeError || (e instanceof DOMException && e.name === "AbortError")
  || (e instanceof Error && (/^Unauthorized$/.test(e.message) || /^5\d\d:/.test(e.message)));
const msgOf = (e: unknown) => (e instanceof Error ? e.message : String(e)).replace(/^\d{3}:\s*/, "").replace(/^\{"detail":"(.*)"\}$/, "$1");

let running = false;
let again = false;
let timer: ReturnType<typeof setTimeout> | null = null;

export function flush() {
  if (running) { again = true; return; }
  running = true;
  void (async () => {
    let offline = false;
    try {
      for (const [leadId, e] of Object.entries(read())) {
        try {
          if (e.body) {
            const rev = e.rev;
            const st = await propertyCareApi.crewSave(leadId, e.body);
            // Only clear what went up: a tick made meanwhile stays to send.
            change(leadId, (cur) => (cur.rev === rev ? { ...cur, body: undefined } : cur));
            cacheState(leadId, st);
            emit({ kind: "state", leadId, st: applyBody(st, read()[leadId]?.body) });
          }
          if (read()[leadId]?.submit) {
            // Wait for this job's inspection photos: the server checks every
            // ticked box has a photo that reached it.
            const photos = (await pending(leadId)).filter((p) => p.section.startsWith("pc_"));
            if (photos.length) continue;
            const st = await propertyCareApi.crewSubmit(leadId);
            change(leadId, (cur) => ({ ...cur, submit: false }));
            cacheState(leadId, st);
            emit({ kind: "submitted", leadId, st });
          }
        } catch (err) {
          if (noSignal(err)) { offline = true; break; }
          // The server said no (office closed it, a photo is really missing):
          // stop retrying this one and say why on the job.
          change(leadId, () => null);
          emit({ kind: "error", leadId, message: msgOf(err) });
        }
      }
    } finally {
      running = false;
    }
    if (again) { again = false; flush(); return; }
    if (Object.keys(read()).length) later(offline ? 15_000 : 5_000);
  })();
}

function later(ms: number) {
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => { timer = null; flush(); }, ms);
}

let started = false;
/** Called once when the app opens: anything left from last time goes up. */
export function startInspectionOutbox() {
  if (started || typeof window === "undefined") return;
  started = true;
  window.addEventListener("online", () => flush());
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") flush(); });
  // A photo got through: a waiting Submit may be able to go now.
  onQueue((ev) => { if (ev.kind === "sent" && ev.section.startsWith("pc_")) flush(); });
  flush();
}
