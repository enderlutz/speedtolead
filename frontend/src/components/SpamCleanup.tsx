import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type SpamItem, type SpamOverview } from "@/lib/api";
import { errMessage } from "@/lib/utils";

/** Contacts → Spam (Alan, 2026-12-21): spam in Sterling's and A&T's
 *  GoHighLevel. New spam is deleted by itself (two reads must agree); old
 *  spam waits here until Alan presses Delete. Deleting removes the contact
 *  and its conversation from GoHighLevel for good. */
export default function SpamCleanup() {
  const [data, setData] = useState<SpamOverview | null>(null);
  const [err, setErr] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState("");
  const [showLog, setShowLog] = useState(false);
  const seeded = useRef(false);

  const load = useCallback(() => {
    api.spamOverview()
      .then((d) => {
        setData(d);
        if (!seeded.current) {
          seeded.current = true;
          setPicked(new Set(d.review.filter((r) => r.sure !== false).map((r) => r.id)));
        }
      })
      .catch((e) => setErr(errMessage(e, "Couldn't load the spam list")));
  }, []);
  useEffect(load, [load]);

  // While a scan runs, check every few seconds; new finds come in ticked.
  const running = !!data?.scan?.running;
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => {
      api.spamOverview().then((d) => {
        setData((old) => {
          const before = new Set((old?.review || []).map((r) => r.id));
          const fresh = d.review.filter((r) => !before.has(r.id) && r.sure !== false).map((r) => r.id);
          if (fresh.length) setPicked((p) => new Set([...p, ...fresh]));
          return d;
        });
      }).catch(() => {});
    }, 3000);
    return () => clearInterval(t);
  }, [running]);

  useEffect(() => {
    if (!confirming) return;
    const t = setTimeout(() => setConfirming(false), 6000);
    return () => clearTimeout(t);
  }, [confirming]);

  const review = data?.review || [];
  const count = useMemo(() => review.filter((r) => picked.has(r.id)).length, [review, picked]);

  const toggle = (id: string) => setPicked((p) => {
    const n = new Set(p);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });

  const doDelete = async () => {
    if (!confirming) { setConfirming(true); return; }
    setConfirming(false);
    setBusy(true);
    setNote("");
    try {
      const ids = review.filter((r) => picked.has(r.id)).map((r) => r.id);
      const out = await api.spamDelete(ids);
      const failed = out.results.filter((r) => !r.ok);
      setNote(`Deleted ${out.deleted}.` + (failed.length ? ` ${failed.length} not deleted: ${[...new Set(failed.map((f) => f.reason))].join(", ")}.` : ""));
      setPicked((p) => new Set([...p].filter((id) => failed.some((f) => f.id === id))));
      load();
    } catch (e) {
      setNote(errMessage(e, "Delete failed. Nothing more was deleted."));
    } finally {
      setBusy(false);
    }
  };

  const keep = async (id: string) => {
    try {
      await api.spamKeep([id]);
      setPicked((p) => { const n = new Set(p); n.delete(id); return n; });
      load();
    } catch (e) {
      setNote(errMessage(e, "Couldn't keep that one"));
    }
  };

  const scan = async (account: "sterling" | "at") => {
    setNote("");
    try {
      const out = await api.spamScan(account);
      if (!out.started) setNote("A scan is already running.");
      load();
    } catch (e) {
      setNote(errMessage(e, "Couldn't start the scan"));
    }
  };

  const flip = async () => {
    if (!data) return;
    try {
      const out = await api.spamSwitch(!data.on);
      setData({ ...data, on: out.on });
    } catch (e) {
      setNote(errMessage(e, "Couldn't change the switch"));
    }
  };

  if (err) return <p className="p-4 text-[15px] text-red-700">{err}</p>;
  if (!data) return <p className="p-4 text-[15px] text-[#6B5E4B]">Loading…</p>;

  const s = data.scan || {};
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold tracking-tight sm:text-2xl">Spam</h1>
        <p className="mt-0.5 text-[14px] text-[#6B5E4B]">
          Lead sellers, marketing and software pitches, funding and insurance offers, scams, robocalls and login codes,
          in Sterling&rsquo;s and A&amp;T&rsquo;s GoHighLevel. Leads, customers, crew and anyone who filled a form are never deleted.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-3 rounded-2xl bg-white p-4 ring-1 ring-[#E4DCCB]">
        <button type="button" onClick={flip}
          className={`inline-flex min-h-11 items-center gap-2 rounded-xl px-4 text-[15px] font-bold ${data.on ? "bg-[#1F1A14] text-white" : "bg-[#F3EEE4] text-[#1F1A14] ring-1 ring-[#E4DCCB]"}`}>
          <span className={`inline-block h-3 w-3 rounded-full ${data.on ? "bg-emerald-400" : "bg-[#B8AC97]"}`} />
          New spam deleted by itself: {data.on ? "On" : "Off"}
        </button>
        <button type="button" disabled={running} onClick={() => scan("sterling")}
          className="min-h-11 rounded-xl bg-white px-4 text-[15px] font-bold ring-1 ring-[#E4DCCB] hover:bg-[#F8F3E7] disabled:opacity-50">
          Scan Sterling
        </button>
        <button type="button" disabled={running} onClick={() => scan("at")}
          className="min-h-11 rounded-xl bg-white px-4 text-[15px] font-bold ring-1 ring-[#E4DCCB] hover:bg-[#F8F3E7] disabled:opacity-50">
          Scan A&amp;T&rsquo;s
        </button>
        {running ? (
          <span className="text-[14px] text-[#6B5E4B]">Scanning {s.account}: read {s.read ?? 0}, found {s.found ?? 0}…</span>
        ) : s.finished ? (
          <span className="text-[14px] text-[#6B5E4B]">
            Last scan ({s.account}): read {s.read ?? 0}, added {s.added ?? 0} to the list{s.error ? `. Stopped: ${s.error}` : ""}.
          </span>
        ) : null}
      </div>

      <div className="rounded-2xl bg-white ring-1 ring-[#E4DCCB]">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E4DCCB] p-4">
          <div className="text-[16px] font-bold">To delete ({review.length})</div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => setPicked(new Set(review.map((r) => r.id)))}
              className="min-h-11 rounded-xl px-3 text-[14px] font-semibold ring-1 ring-[#E4DCCB] hover:bg-[#F8F3E7]">Tick all</button>
            <button type="button" onClick={() => setPicked(new Set())}
              className="min-h-11 rounded-xl px-3 text-[14px] font-semibold ring-1 ring-[#E4DCCB] hover:bg-[#F8F3E7]">Untick all</button>
            <button type="button" disabled={busy || count === 0} onClick={doDelete}
              className={`min-h-11 rounded-xl px-4 text-[15px] font-bold text-white disabled:opacity-50 ${confirming ? "bg-red-700" : "bg-[#1F1A14]"}`}>
              {busy ? "Deleting…" : confirming ? `Yes, delete ${count} from GoHighLevel for good` : `Delete ${count} ticked`}
            </button>
          </div>
        </div>
        {note ? <p className="border-b border-[#E4DCCB] px-4 py-3 text-[14px]">{note}</p> : null}
        {review.length === 0 ? (
          <p className="p-4 text-[15px] text-[#6B5E4B]">Nothing waiting. Press Scan to look through an account.</p>
        ) : (
          <ul className="divide-y divide-[#EFE8DA]">
            {review.map((r) => <Row key={r.id} r={r} on={picked.has(r.id)} toggle={() => toggle(r.id)} keep={() => keep(r.id)} />)}
          </ul>
        )}
      </div>

      <div className="rounded-2xl bg-white ring-1 ring-[#E4DCCB]">
        <button type="button" onClick={() => setShowLog((v) => !v)}
          className="flex min-h-11 w-full items-center justify-between p-4 text-left text-[16px] font-bold">
          Deleted lately ({data.deleted.length})
          <span className="text-[14px] font-semibold text-[#6B5E4B]">{showLog ? "Hide" : "Show"}</span>
        </button>
        {showLog ? (
          <ul className="divide-y divide-[#EFE8DA] border-t border-[#E4DCCB]">
            {data.deleted.map((r, i) => (
              <li key={`${r.id}-${i}`} className="px-4 py-3 text-[14px]">
                <div className="font-semibold">{r.name || r.phone || "No name"} <span className="font-normal text-[#6B5E4B]">· {r.account} · {r.why}</span></div>
                <div className="text-[#6B5E4B]">
                  {r.by === "automatic" ? "Deleted by itself" : `Deleted by ${r.by}`}
                  {r.at ? `, ${new Date(r.at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}` : ""}
                </div>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

function Row({ r, on, toggle, keep }: { r: SpamItem; on: boolean; toggle: () => void; keep: () => void }) {
  return (
    <li className="flex gap-3 p-4">
      <label className="flex min-h-11 min-w-11 cursor-pointer items-start justify-center pt-1">
        <input type="checkbox" checked={on} onChange={toggle} className="h-5 w-5 accent-[#1F1A14]" />
      </label>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[15px] font-bold">{r.name || r.phone || "No name"}</span>
          {r.name && r.phone ? <span className="text-[14px] text-[#6B5E4B]">{r.phone}</span> : null}
          <span className="rounded-full bg-[#F3EEE4] px-2 text-[13px] font-semibold">{r.account}</span>
          {r.sure === false ? <span className="rounded-full bg-amber-100 px-2 text-[13px] font-semibold text-amber-900">Not sure</span> : null}
        </div>
        <div className="text-[14px] font-semibold text-[#8A5A2B]">{r.why}</div>
        {r.said ? <p className="mt-1 line-clamp-3 text-[14px] text-[#4A4033]">{r.said}</p> : null}
      </div>
      <button type="button" onClick={keep}
        className="min-h-11 shrink-0 self-start rounded-xl px-3 text-[14px] font-semibold ring-1 ring-[#E4DCCB] hover:bg-[#F8F3E7]">
        Not spam
      </button>
    </li>
  );
}
