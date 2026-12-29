// /pay/{token}: the page a customer lands on from a payment text. Stripe's
// payment form sits on our own page (Apple Pay or Google Pay on top, then
// card, Cash App and bank), under our own Pay button. The card fields are
// Stripe's iframes; nothing about the card ever touches this page. If the
// form can't load (an in-app browser, a blocked script, a server without
// this mode yet), the one-button jump to Stripe's hosted page takes over.
//
// The look (Alan, 2026-10-22, approved on the mockup page): white, Inter
// for everything, a serif only for the headline and the amount, hairline
// rows instead of boxes, the fields inside one soft panel with "Secured by
// Stripe" beside them, one black Pay button, gold as a hairline. The
// research behind it is in components/proposal/PayPageMock.tsx.
//
// Raw fetch on purpose: the dashboard's API client bounces a 401 to the
// staff login, which is the wrong place to drop a customer.
import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { Check, Lock, Phone, Star } from "lucide-react";
import { formatCurrency } from "@/lib/utils";
import { InvoiceSheet } from "@/components/InvoiceSheet";
import { BankClearing } from "@/components/BankClearing";
import { TermsBody } from "@/components/proposal/TermsBody";

import { API_BASE as BASE } from "@/lib/apiBase";
const GOLD = "#C9972F";
const INK = "#111110";
const PHONE = "346-589-7877";
const SERIF = "'Instrument Serif', Georgia, 'Times New Roman', serif";
const SANS = "'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif";
// Google Fonts serves the page and Stripe's iframes alike (Stripe takes a
// stylesheet address, so no font file of ours needs a CORS header).
const FONTS_URL = "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Instrument+Serif:ital@0;1&display=swap";

function useFonts() {
  useEffect(() => {
    if (document.getElementById("pay-fonts")) return;
    document.head.appendChild(Object.assign(document.createElement("link"), { id: "pay-fonts", rel: "stylesheet", href: FONTS_URL }));
  }, []);
}

export type InvoiceItem = {
  name: string; description: string; amount: number; discount?: number; discount_label?: string; total_discount?: boolean;
  /** Quantity × price each (stored as qty; the builder's preview sends quantity). */
  qty?: number; quantity?: number; unit_price?: number;
};

export type Info = {
  kind: string; label: string; amount: number; description: string; status: string;
  first_name: string; address: string; configured: boolean;
  /** Paid from their bank, still clearing: no way to pay again. */
  processing?: boolean;
  items?: InvoiceItem[]; credit?: number;
  name?: string; invoice_number?: string; date?: string; financing?: boolean;
  /** YYYY-MM-DD; empty = due upon receipt. */
  due_date?: string | null;
  /** Made by the proposal's Apply for Klarna button: this page walks them through Klarna. */
  klarna?: boolean;
  /** Stripe's public key, so the payment form can show on this page. */
  publishable_key?: string;
  /** The lead has an email for the receipt; when not, the form asks for one. */
  has_email?: boolean;
  /** The whole job, so a deposit page can show what it comes off. */
  job_total?: number;
  /** The final bill offers a tip for the crew (backend services/tips.py). */
  tips?: boolean;
  /** One of their fence's after photos, shown over the tip question. */
  tip_photo?: string | null;
  /** All their after photos, to swipe through over the tip question. */
  tip_photos?: string[];
};

// Stripe.js, loaded from Stripe when the page needs it. Only the parts this
// page calls (the Checkout Elements SDK: a Checkout Session drawn with the
// Payment Element and the Express Checkout buttons on our own page).
type StripeEl = { mount: (el: HTMLElement) => void; destroy: () => void; on: (ev: string, cb: (e: never) => void) => void };
type ConfirmResult = { type: "success" } | { type: "error"; error: { message: string } };
type CheckoutActions = { confirm: (o?: Record<string, unknown>) => Promise<ConfirmResult> };
type CheckoutSession = { total?: { total?: { amount?: string } }; canConfirm?: boolean };
type CheckoutSdk = {
  on: (ev: "change", cb: (session: CheckoutSession) => void) => void;
  createPaymentElement: (o?: Record<string, unknown>) => StripeEl;
  createExpressCheckoutElement: (o?: Record<string, unknown>) => StripeEl;
  loadActions: () => Promise<{ type: "success"; actions: CheckoutActions } | { type: "error"; error: { message: string } }>;
};
type StripeJs = {
  initCheckoutElementsSdk: (o: { clientSecret: Promise<string> | string; elementsOptions?: Record<string, unknown> }) => CheckoutSdk;
};
declare global { interface Window { Stripe?: (pk: string) => StripeJs } }
// Stripe.js by release name: /v3/ is frozen on the old "acacia" release,
// which now refuses initCheckout ("You must upgrade to the Basil release or
// higher"), so every pay page fell back to the plain button that opens
// Stripe's own page (found 2026-11-21). Clover takes our clientSecret as is.
const STRIPE_JS = "https://js.stripe.com/clover/stripe.js";
function loadStripeJs(): Promise<void> {
  if (window.Stripe) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${STRIPE_JS}"]`);
    const tag = existing || Object.assign(document.createElement("script"), { src: STRIPE_JS, async: true });
    tag.addEventListener("load", () => (window.Stripe ? resolve() : reject(new Error("Stripe didn't load"))));
    tag.addEventListener("error", () => reject(new Error("Stripe didn't load")));
    if (!existing) document.head.appendChild(tag);
  });
}

// How Stripe's fields are drawn, in Stripe's Appearance API names: Inter,
// 16px inputs (no zoom on a phone), 10px corners, a hairline border that
// turns black on the field being typed in, the accordion items as quiet
// white rows. The primary colour is ink, so radios and focus rings match
// the Pay button; gold stays a hairline on the page itself.
const APPEARANCE = {
  theme: "stripe",
  variables: {
    colorPrimary: INK, colorBackground: "#FFFFFF", colorText: INK, colorTextSecondary: "#6B6963",
    colorTextPlaceholder: "#9B9890", colorDanger: "#B3261E", colorIcon: "#6B6963",
    fontFamily: SANS, fontSizeBase: "16px", fontWeightNormal: "500", borderRadius: "10px", spacingUnit: "4px",
    focusBoxShadow: `0 0 0 1px ${INK}`, focusOutline: "none",
  },
  rules: {
    ".Input": { border: "1px solid #D8D5CE", boxShadow: "none", padding: "13px 14px" },
    ".Input:focus": { border: `1px solid ${INK}`, boxShadow: `0 0 0 1px ${INK}` },
    ".Input--invalid": { border: "1px solid #B3261E", boxShadow: "none" },
    ".Label": { fontSize: "13px", fontWeight: "500", color: "#55534D", marginBottom: "6px" },
    ".AccordionItem": { border: "1px solid #E3E1DB", boxShadow: "none", padding: "13px 16px", fontWeight: "500", backgroundColor: "#FFFFFF" },
    ".AccordionItem--selected": { border: `1px solid ${INK}`, boxShadow: "0 1px 2px rgba(0,0,0,0.04)", color: INK },
    ".Tab": { border: "1px solid #E3E1DB", boxShadow: "none", fontWeight: "500" },
    ".Tab--selected": { border: `1px solid ${INK}`, boxShadow: "none", color: INK },
    ".Block": { border: "1px solid #E3E1DB", boxShadow: "none" },
    ".Error": { fontSize: "13px", fontWeight: "500" },
    ".TermsText": { fontSize: "12px", color: "#8F8C84" },
  },
};

const EMAIL_OK = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

/** Stripe's payment form on this page: the Apple Pay, Google Pay and Link
 *  buttons on top when the phone has them, then the card fields, Cash App
 *  and bank in an accordion, then our own Pay button. The server makes a
 *  Checkout Session in `elements` mode; paying goes to the same after page
 *  and the same webhook as the hosted page. If any of it can't load,
 *  `onFail` hands the page back to the one-button jump. */
/** Final bills of $1,000 or more open on "pay from your bank account" first
 * (Alan, 2026-11-21): a bank payment costs us 0.8% capped at $5, a card 2.9%
 * + 30c, so about $40 less on a $1,400 bill. Card, Apple Pay and Google Pay
 * stay right under it. Deposits keep card first (they must clear now). */
const BANK_FIRST_FROM = 1000;
const BANK_ORDER = ["us_bank_account", "card", "link", "cashapp", "amazon_pay"];

function StripeForm({ token, pk, preview, amount, tipCents = 0, needEmail, bankFirst = false, onFail, onTerms, onProcessing }: {
  token: string; pk: string; preview: boolean; amount: number; tipCents?: number; needEmail: boolean; bankFirst?: boolean; onFail: () => void; onTerms: () => void; onProcessing: () => void;
}) {
  const walletBox = useRef<HTMLDivElement | null>(null);
  const formBox = useRef<HTMLDivElement | null>(null);
  const actions = useRef<CheckoutActions | null>(null);
  const emailRef = useRef("");
  const [ready, setReady] = useState(false);
  const [wallets, setWallets] = useState(false);
  const [total, setTotal] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The email on file can't work, so this checkout went without one.
  const [askEmail, setAskEmail] = useState(false);
  const wantEmail = needEmail || askEmail;
  emailRef.current = email;

  // The moment they mean to pay, so the office's NOT PAID YET alert still
  // fires if nothing lands; the typed email is kept on the lead.
  // False when this bill is already paid, or a bank payment on it is still
  // clearing (a form left open in another tab): nothing goes to Stripe. A
  // slow or failed answer never stops a payment.
  const tapped = async (): Promise<boolean> => {
    const told = fetch(`${BASE}/api/pay/${encodeURIComponent(token)}/tapped`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preview, email: emailRef.current.trim() }), keepalive: true,
    }).then((r) => (r.ok ? r.json() : {})).catch(() => ({})) as Promise<{ paid?: boolean; processing?: boolean }>;
    const d = await Promise.race([told, new Promise<{ paid?: boolean; processing?: boolean }>((res) => setTimeout(() => res({}), 3000))]);
    if (d.processing) { onProcessing(); return false; }
    if (d.paid) { window.location.replace(`/after/${token}`); return false; }
    return true;
  };

  useEffect(() => {
    let dead = false;
    let mounted = false;
    let pay: StripeEl | null = null;
    let express: StripeEl | null = null;
    const giveUp = setTimeout(() => { if (!dead && !mounted) onFail(); }, 20000);
    const fetchSecret = async (): Promise<string> => {
      let r: Response | null = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          r = await fetch(`${BASE}/api/pay/${encodeURIComponent(token)}/session`, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ elements: true, preview, tip_cents: tipCents }),
          });
          if (r.status < 500) break;
        } catch { r = null; }
        await new Promise((res) => setTimeout(res, 2000));
      }
      const data = (r ? await r.json().catch(() => ({})) : {}) as { client_secret?: string; url?: string; paid?: boolean; processing?: boolean; need_email?: boolean };
      if (data.processing) { onProcessing(); return new Promise<string>(() => {}); }
      if (data.paid && data.url) { window.location.assign(data.url); return ""; }
      if (data.need_email && !dead) setAskEmail(true);
      if (!r || !r.ok || !data.client_secret) {
        // A server without this mode yet answers with the hosted address;
        // the button takes over instead of Stripe's own error.
        onFail();
        // The form is being torn down; leave Stripe waiting rather than
        // surfacing an error of its own.
        return new Promise<string>(() => {});
      }
      return data.client_secret;
    };
    (async () => {
      try {
        await loadStripeJs();
        const stripe = window.Stripe!(pk);
        const checkout = stripe.initCheckoutElementsSdk({
          clientSecret: fetchSecret(), elementsOptions: { appearance: APPEARANCE, fonts: [{ cssSrc: FONTS_URL }], loader: "auto" },
        });
        // Stripe insists the page shows the session's own total.
        checkout.on("change", (s: CheckoutSession) => { const a = s?.total?.total?.amount; if (a && !dead) setTotal(a); });
        if (dead) return;
        express = checkout.createExpressCheckoutElement({
          buttonHeight: 52, buttonType: { applePay: "plain", googlePay: "plain" },
          // No emailRequired: Stripe.js clover refuses it ("not an accepted
          // parameter") and the whole form fell back to the plain button.
          layout: { maxColumns: 1, maxRows: 3, overflow: "never" },
        });
        express.on("availablepaymentmethodschange", (e: never) => {
          const { paymentMethods } = e as unknown as { paymentMethods: Record<string, boolean> | undefined };
          if (!dead) setWallets(!!paymentMethods);
        });
        if (walletBox.current) express.mount(walletBox.current);
        // No Link inside the form (Alan, 2026-11-21): Link brought "Klarna,
        // powered by Link" onto every bill, even with Klarna off, and Klarna
        // costs us about 6%. Klarna only comes from its own button when the
        // customer asked for it. Link is card pricing anyway.
        pay = checkout.createPaymentElement(bankFirst ? {
          layout: { type: "accordion", radios: "if_multiple", spacedAccordionItems: true, visibleAccordionItemsCount: 0, defaultCollapsed: false },
          paymentMethodOrder: BANK_ORDER, wallets: { link: "never" },
        } : {
          layout: { type: "accordion", radios: "if_multiple", spacedAccordionItems: true, visibleAccordionItemsCount: 0 },
          wallets: { link: "never" },
        });
        pay.on("ready", () => { mounted = true; if (!dead) setReady(true); });
        pay.on("loaderror", () => { if (!dead) onFail(); });
        if (formBox.current) pay.mount(formBox.current);
        const loaded = await checkout.loadActions();
        if (loaded.type !== "success") throw new Error(loaded.error.message);
        actions.current = loaded.actions;
        express.on("confirm", async (ev: never) => {
          if (!(await tapped())) return;
          const mail = emailRef.current.trim();
          void loaded.actions.confirm({ expressCheckoutConfirmEvent: ev, ...(mail ? { email: mail } : {}) })
            .then((res) => { if (res.type === "error" && !dead) setError(res.error.message); });
        });
      } catch {
        if (!dead) onFail();
      }
    })();
    return () => { dead = true; clearTimeout(giveUp); pay?.destroy(); express?.destroy(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mounts once per link
  }, [token, pk]);

  const payNow = async () => {
    if (busy || !actions.current) return;
    const mail = email.trim();
    if (wantEmail && !EMAIL_OK.test(mail)) { setError("Type the email for your receipt."); return; }
    setBusy(true);
    setError("");
    if (!(await tapped())) return;
    try {
      const res = await actions.current.confirm(mail ? { email: mail } : {});
      // Paid: Stripe sends them to the after page. Only an error comes back here.
      if (res.type === "error") { setError(res.error.message); setBusy(false); }
    } catch {
      setError("Something went wrong. Try again, or call us.");
      setBusy(false);
    }
  };

  return (
    <div className="relative">
      {!ready && (
        <div className="flex min-h-[240px] flex-col items-center justify-center gap-3 text-[14px] font-medium text-[#6B6963]">
          <span className="h-8 w-8 animate-spin rounded-full border-[3px] border-[#E3E1DB] border-t-[#111110]" />
          Loading secure payment…
        </div>
      )}
      <div className={ready ? "" : "h-0 overflow-hidden opacity-0"}>
        {bankFirst ? (
          <div className="mb-3">
            <p className="text-[17px] font-semibold">Pay from your bank account</p>
            <p className="mt-1 text-[15px] text-[#55534D]">The easiest way for a bill this size. Connect your bank securely through Stripe in a few taps.</p>
          </div>
        ) : (
          /* Apple Pay, Google Pay, Link: only when this phone has one. */
          <div className={wallets ? "" : "hidden"}>
            <div ref={walletBox} />
            <div className="my-4 flex items-center gap-3 text-[12px] font-medium text-[#8F8C84]">
              <span className="h-px flex-1 bg-[#E3E1DB]" />or<span className="h-px flex-1 bg-[#E3E1DB]" />
            </div>
          </div>
        )}
        <div ref={formBox} />
        {wantEmail ? (
          <label className="mt-4 block">
            <span className="mb-1.5 block text-[13px] font-medium text-[#55534D]">Email for your receipt</span>
            <input type="email" inputMode="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com"
              className="h-12 w-full rounded-[10px] border border-[#D8D5CE] bg-white px-3.5 text-[16px] font-medium text-[#111110] outline-none placeholder:text-[#9B9890] focus:border-[#111110] focus:ring-1 focus:ring-[#111110]" />
          </label>
        ) : null}
        <button type="button" onClick={() => void payNow()} disabled={busy}
          className="mt-4 flex h-14 w-full items-center justify-center gap-2 rounded-xl bg-[#111110] text-[17px] font-semibold text-white active:scale-[0.98] disabled:opacity-60">
          <Lock className="h-4 w-4" /> {busy ? "Paying…" : `Pay ${total || formatCurrency(amount + tipCents / 100)}`}
        </button>
        {error ? <p className="mt-3 rounded-[10px] bg-rose-50 px-3 py-2 text-[14px] font-medium text-rose-800">{error}</p> : null}
        {bankFirst ? (
          /* Apple Pay / Google Pay under the bank option, not over it. */
          <div className={wallets ? "" : "hidden"}>
            <div className="my-4 flex items-center gap-3 text-[12px] font-medium text-[#8F8C84]">
              <span className="h-px flex-1 bg-[#E3E1DB]" />or pay with<span className="h-px flex-1 bg-[#E3E1DB]" />
            </div>
            <div ref={walletBox} />
          </div>
        ) : null}
        <p className="mt-3 text-center text-[12px] leading-relaxed text-[#8F8C84]">
          By paying, you agree to our <button type="button" onClick={onTerms} className="inline-flex min-h-[44px] items-center font-semibold underline underline-offset-2">Terms</button>.
          Your card details go to Stripe, never to us.
        </p>
      </div>
    </div>
  );
}

/** One line of proof: the stars, the reviews, who we are. */
function ProofLine() {
  const [reviews, setReviews] = useState<{ rating: number | null; total: number } | null>(null);
  useEffect(() => {
    let live = true;
    fetch(`${BASE}/api/public/reviews`).then((r) => (r.ok ? r.json() : null))
      .then((d: { rating: number | null; total: number } | null) => { if (live && d && d.total) setReviews({ rating: d.rating, total: d.total }); })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return (
    <div className="mt-7 flex items-center gap-2 text-[13px] text-[#6B6963]">
      <span className="flex items-center gap-0.5">{[0, 1, 2, 3, 4].map((i) => <Star key={i} className="h-3.5 w-3.5 fill-[#C9972F] text-[#C9972F]" />)}</span>
      <span>
        {reviews ? <><span className="font-semibold text-[#111110]">{reviews.rating ? reviews.rating.toFixed(1) : "5.0"}</span> · {reviews.total} Google reviews · </> : null}
        Sister company of A&amp;T Pressure Washing, Houston
      </span>
    </div>
  );
}

export default function PayLink() {
  const { token } = useParams<{ token: string }>();
  const [info, setInfo] = useState<Info | "loading" | "gone">("loading");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [terms, setTerms] = useState(false);
  // A deposit link lives 7 days; the API says so with a 410 and a sentence.
  const [goneWhy, setGoneWhy] = useState("");
  // Stripe's form on the page; when it can't load, the one-button jump.
  const [embedFailed, setEmbedFailed] = useState(false);
  // The crew tip on the final bill, in cents. No tip until they pick one.
  const [tipCents, setTipCents] = useState(0);
  const isPreview = new URLSearchParams(window.location.search).get("preview") === "1";
  useFonts();

  useEffect(() => {
    let alive = true;
    document.title = "Pay Sterling Fence Staining";
    (async () => {
      try {
        // Staff open their own links with ?preview=1 so it never counts as the customer's view.
        const preview = new URLSearchParams(window.location.search).get("preview") === "1" ? "?preview=1" : "";
        // A server restart (a deploy) takes about a minute. Keep trying
        // through it instead of telling the customer the link is dead
        // (Alan hit exactly that on Jeff's link, 2026-10-17). Only a real
        // 404 or 410 is final.
        let r: Response | null = null;
        for (let attempt = 0; attempt < 8 && alive; attempt++) {
          try {
            r = await fetch(`${BASE}/api/pay/${encodeURIComponent(token || "")}${preview}`);
            if (r.ok || r.status === 404 || r.status === 410) break;
          } catch { r = null; }
          await new Promise((res) => setTimeout(res, 1500 + attempt * 1500));
        }
        if (!r) throw new Error("offline");
        if (!r.ok) {
          if (r.status === 410) {
            const why = (await r.json().catch(() => ({}))) as { detail?: string };
            if (alive) setGoneWhy(why.detail || "");
          }
          throw new Error(String(r.status));
        }
        const data = (await r.json()) as Info;
        if (!alive) return;
        if (data.status === "paid") {
          window.location.replace(`/after/${token}`);
          return;
        }
        setInfo(data);
      } catch {
        if (alive) setInfo("gone");
      }
    })();
    return () => { alive = false; };
  }, [token]);

  const bankStarted = () => setInfo((i) => (typeof i === "string" ? i : { ...i, processing: true }));

  const pay = async (method = "") => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      // Same patience on the Pay tap: a restart mid-tap retries, not errors.
      let r: Response | null = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          r = await fetch(`${BASE}/api/pay/${encodeURIComponent(token || "")}/session`, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ method, preview: isPreview, tip_cents: method === "klarna" ? 0 : tipCents }),
          });
          if (r.status < 500) break;
        } catch { r = null; }
        await new Promise((res) => setTimeout(res, 2000));
      }
      if (!r) throw new Error("Can't reach the server right now. Give it a few seconds and tap again.");
      const data = (await r.json().catch(() => ({}))) as { url?: string; detail?: string; processing?: boolean };
      if (data.processing) { bankStarted(); return; }
      if (!r.ok || !data.url) throw new Error(data.detail || "Stripe couldn't start the payment.");
      window.location.assign(data.url);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong. Try again.");
      setBusy(false);
    }
  };

  if (info === "gone") {
    return (
      <Shell>
        <h1 className="font-heading text-3xl font-bold leading-tight">{goneWhy ? "This link has expired." : "This link isn't active."}</h1>
        <p className="mt-2 text-[17px] text-[#15130F]/80">{goneWhy || "If you were expecting to pay, call or text us and we'll send a fresh one."}</p>
        <Contact />
      </Shell>
    );
  }
  if (info === "loading") {
    return <Shell><p className="flex items-center gap-2 text-[17px] font-semibold text-[#15130F]/75"><span className="h-5 w-5 animate-spin rounded-full border-[3px] border-[#15130F]/10 border-t-[#C9972F]" /> Loading your secure payment page…</p></Shell>;
  }
  // Paid from their bank and still clearing: say so, and offer no way to pay.
  if (info.processing) return <Shell><BankClearing firstName={info.first_name} amount={info.amount} /></Shell>;
  const deposit = info.kind === "deposit";
  // Apply for Klarna (Alan, 2026-10-14): Exolei landed on "here's what's due"
  // and never knew Klarna was the next step. This page says it plainly, and
  // Stripe opens with Klarna as the only choice.
  if (info.klarna && info.configured) {
    return (
      <Shell>
        <p className="text-[13px] font-bold uppercase tracking-[0.2em]" style={{ color: "#8C6224" }}>Pay over time</p>
        <h1 className="mt-1 font-heading text-3xl font-bold leading-tight">{info.first_name ? `Hi ${info.first_name}, ` : ""}apply for Klarna.</h1>
        <div className="mt-4 rounded-2xl bg-white p-4 ring-1 ring-[#15130F]/10">
          <div className="flex items-center gap-3">
            <span className="flex h-9 w-20 shrink-0 items-center justify-center rounded-md bg-[#FFB3C7] text-[18px] font-black tracking-tight text-black">Klarna.</span>
            <div>
              <p className="text-[15px] text-[#15130F]/75">Your fence, paid over time</p>
              <p className="font-heading text-3xl font-bold leading-none tabular-nums">{formatCurrency(info.amount)}</p>
            </div>
          </div>
          {info.description ? <p className="mt-3 text-[15px] text-[#15130F]/80">{info.description.replace(/, financed on the proposal$/, "")}</p> : null}
          {info.address ? <p className="mt-0.5 text-[15px] text-[#15130F]/80">{info.address}</p> : null}
        </div>
        <ol className="mt-4 space-y-3">
          {[
            ["Tap “Continue to Klarna” below.", "It opens Klarna's secure page."],
            ["Pick 4 payments or a monthly plan.", "Klarna asks a few quick questions."],
            ["See your plan before you agree.", "Checking doesn't affect your credit score. Nothing is charged until you say yes."],
          ].map(([a, b], i) => (
            <li key={a} className="flex items-start gap-3">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#15130F] text-[15px] font-bold text-[#E3BE63]">{i + 1}</span>
              <span className="pt-0.5"><span className="block text-[17px] font-bold leading-snug">{a}</span><span className="block text-[15px] leading-snug text-[#15130F]/75">{b}</span></span>
            </li>
          ))}
        </ol>
        <button type="button" onClick={() => void pay("klarna")} disabled={busy}
          className="mt-5 flex h-14 w-full items-center justify-center gap-2 rounded-xl bg-[#111110] text-[17px] font-semibold text-white active:scale-[0.98] disabled:opacity-60">
          {busy ? "Opening Klarna…" : "Continue to Klarna"}
        </button>
        <p className="mt-2 text-center text-[14px] text-[#15130F]/75">Once Klarna says yes, your job is paid and your dates get booked.</p>
        <p className="mt-1 text-center text-[14px] text-[#15130F]/75">By paying, you agree to our <button type="button" onClick={() => setTerms(true)} className="inline-flex min-h-[44px] items-center font-bold text-[#8C6224] underline underline-offset-2">Terms</button>.</p>
        {error ? <p className="mt-3 rounded-xl bg-rose-50 px-3 py-2 text-[15px] font-semibold text-rose-800">{error}</p> : null}
        <button type="button" onClick={() => void pay()} disabled={busy}
          className="mt-4 flex min-h-[44px] w-full items-center justify-center text-[15px] font-semibold text-[#15130F]/80 underline underline-offset-2">
          Rather pay it all now by card?
        </button>
        {terms ? <TermsSheet onClose={() => setTerms(false)} /> : null}
        <p className="mt-6 flex items-center justify-center gap-2 text-[13px] text-[#15130F]/65"><Lock className="h-3.5 w-3.5" /> Secure checkout by Stripe</p>
        <Contact />
      </Shell>
    );
  }
  // The form on the page is the default; ?hosted=1 forces the old one-button
  // jump to Stripe's page (for tracing a phone that can't load the form).
  const wantHosted = new URLSearchParams(window.location.search).get("hosted") === "1";
  const useForm = !wantHosted && info.configured && !!info.publishable_key && !embedFailed;
  const invoice = !deposit && !!info.items?.length;
  return (
    <Shell>
      <p className="text-[11px] font-semibold uppercase tracking-[0.22em] text-[#6B6963]">{info.label}</p>
      <h1 className="mt-2 text-[34px] font-normal leading-[1.1] tracking-[-0.01em]" style={{ fontFamily: SERIF }}>
        {info.first_name ? `Hi ${info.first_name}, ` : ""}{deposit ? "this books your spot." : invoice ? "here's your invoice." : "here's what's due."}
      </h1>
      {invoice ? <InvoiceSheet info={info} /> : (
        <>
          {/* The amount, then what it's for. Whitespace and hairlines, no boxes. */}
          <p className="mt-7 text-[60px] leading-none tracking-[-0.02em] tabular-nums" style={{ fontFamily: SERIF }}>{formatCurrency(info.amount)}</p>
          <p className="mt-2 text-[14px] font-medium text-[#6B6963]">{deposit ? "Deposit today" : "Due today"}</p>
          <dl className="mt-6 divide-y divide-[#ECEAE5] border-y border-[#ECEAE5] text-[15px]">
            {info.description ? <div className="flex justify-between gap-4 py-3"><dt className="text-[#6B6963]">For</dt><dd className="text-right font-medium">{info.description.replace(/, reserved on the proposal$/, "")}</dd></div> : null}
            {info.address ? <div className="flex justify-between gap-4 py-3"><dt className="text-[#6B6963]">Property</dt><dd className="text-right font-medium">{info.address}</dd></div> : null}
            {deposit && info.job_total ? <div className="flex justify-between gap-4 py-3"><dt className="text-[#6B6963]">Job total</dt><dd className="text-right font-medium">{formatCurrency(info.job_total)}</dd></div> : null}
          </dl>
          {deposit ? (
            <p className="mt-3 flex items-center gap-2 text-[14px] text-[#6B6963]">
              <Check className="h-4 w-4 shrink-0" style={{ color: GOLD }} /> Comes off your total. Holds your dates.
            </p>
          ) : null}
        </>
      )}

      {info.configured ? (
        <>
          {info.tips ? <TipPicker amount={info.amount} tipCents={tipCents} onChange={setTipCents} photos={info.tip_photos?.length ? info.tip_photos : info.tip_photo ? [info.tip_photo] : []} /> : null}
          {/* The payment panel: one soft block, the lock line next to the fields. */}
          <div className="mt-7 rounded-2xl bg-[#F6F5F2] p-4">
            <div className="mb-4 flex items-center justify-between">
              <p className="flex items-center gap-2 text-[15px] font-semibold"><Lock className="h-4 w-4 text-[#2F5137]" /> Pay securely</p>
              <span className="text-[12px] font-medium text-[#8F8C84]">Secured by Stripe</span>
            </div>
            {useForm ? (
              <StripeForm key={`${token}:${tipCents}`} token={token || ""} pk={info.publishable_key!} preview={isPreview} amount={info.amount} tipCents={tipCents}
                needEmail={info.has_email === false} bankFirst={info.kind !== "deposit" && info.amount >= BANK_FIRST_FROM}
                onFail={() => setEmbedFailed(true)} onTerms={() => setTerms(true)} onProcessing={bankStarted} />
            ) : (
              <>
                <button type="button" onClick={() => void pay()} disabled={busy}
                  className="flex h-14 w-full items-center justify-center gap-2 rounded-xl bg-[#111110] text-[17px] font-semibold text-white active:scale-[0.98] disabled:opacity-60">
                  <Lock className="h-4 w-4" /> {busy ? "Opening secure checkout…" : `Pay ${formatCurrency(info.amount + tipCents / 100)}`}
                </button>
                <p className="mt-3 text-center text-[13px] text-[#6B6963]">Opens Stripe's secure payment page: Apple Pay, Google Pay, card, Cash App or bank.</p>
                <p className="mt-2 text-center text-[12px] leading-relaxed text-[#8F8C84]">
                  By paying, you agree to our <button type="button" onClick={() => setTerms(true)} className="inline-flex min-h-[44px] items-center font-semibold underline underline-offset-2">Terms</button>.
                  Your card details go to Stripe, never to us.
                </p>
                {/* Stripe's page stayed blank on a customer's phone (Jeff, 2026-10-16): say what to do. */}
                <p className="mt-3 rounded-[10px] bg-white px-3 py-3 text-[13px] text-[#55534D] ring-1 ring-[#E3E1DB]">
                  <b className="text-[#111110]">Payment page stays blank?</b> Open this link in Safari or Chrome (not inside your email or Facebook app), or call or text us at {PHONE} and we'll send another way to pay.
                </p>
                {error ? <p className="mt-3 rounded-[10px] bg-rose-50 px-3 py-2 text-[14px] font-medium text-rose-800">{error}</p> : null}
              </>
            )}
          </div>
          {terms ? <TermsSheet onClose={() => setTerms(false)} /> : null}
          <ProofLine />
          {deposit ? (
            <p className="mt-3 text-[12px] leading-relaxed text-[#8F8C84]">
              The deposit comes off your total and holds your dates. Once your dates are set it isn't refundable, because we've turned other work away for them.
            </p>
          ) : null}
        </>
      ) : (
        <p className="mt-6 rounded-[10px] bg-[#F6F5F2] px-3 py-3 text-[15px]">Online payments are being set up. Call or text us and we'll take care of it.</p>
      )}
      <Contact />
    </Shell>
  );
}

/** A tip for the crew, on the final bill only (Alan, 2026-11-18). Big flat
 * buttons, "No tip" picked to start, and the total says what they'll pay.
 * 2026-11-21: their finished fence on top (people tip for what they see),
 * "No tip" stays a plain outlined button instead of the black one, and a
 * thank-you once they pick an amount. */
/** Their finished fence, every after photo, swiped left and right (Alan,
 * 2026-11-21: one still photo looked flat). Native scroll-snap so it swipes
 * like the phone's own photos; dots + "2 of 8" show there's more, and arrows
 * for a mouse. A photo that fails to load drops out. */
function FencePhotos({ photos }: { photos: string[] }) {
  const [bad, setBad] = useState<Set<string>>(() => new Set());
  const [at, setAt] = useState(0);
  const [big, setBig] = useState<number | null>(null);
  const strip = useRef<HTMLDivElement>(null);
  const list = photos.filter((u) => !bad.has(u));
  if (!list.length) return null;
  const go = (i: number) => {
    const el = strip.current;
    if (el) el.scrollTo({ left: Math.max(0, Math.min(i, list.length - 1)) * el.clientWidth, behavior: "smooth" });
  };
  const onScroll = () => {
    const el = strip.current;
    if (el && el.clientWidth) setAt(Math.round(el.scrollLeft / el.clientWidth));
  };
  const arrow = "absolute top-1/2 hidden h-11 w-11 -translate-y-1/2 items-center justify-center rounded-full bg-white/90 text-[22px] text-[#111110] shadow ring-1 ring-black/10 sm:flex";
  return (
    <figure className="mb-4 overflow-hidden rounded-2xl ring-1 ring-[#ECEAE5]">
      <div className="relative">
        <div ref={strip} onScroll={onScroll} className="flex snap-x snap-mandatory overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {list.map((u, i) => (
            <img key={u} src={u} alt={`Your finished fence, photo ${i + 1} of ${list.length}`} draggable={false}
              loading={i < 2 ? "eager" : "lazy"} className="h-72 w-full shrink-0 cursor-zoom-in snap-center object-cover"
              onClick={() => setBig(i)}
              onError={() => setBad((b) => new Set(b).add(u))} />
          ))}
        </div>
        {list.length > 1 ? (
          <>
            <span className="absolute right-3 top-3 rounded-full bg-black/60 px-2.5 py-1 text-[13px] font-semibold text-white">{Math.min(at, list.length - 1) + 1} of {list.length}</span>
            {at > 0 ? <button type="button" aria-label="Previous photo" onClick={() => go(at - 1)} className={`${arrow} left-3`}>&lsaquo;</button> : null}
            {at < list.length - 1 ? <button type="button" aria-label="Next photo" onClick={() => go(at + 1)} className={`${arrow} right-3`}>&rsaquo;</button> : null}
          </>
        ) : null}
      </div>
      <figcaption className="flex items-center justify-between gap-3 bg-[#F6F5F2] px-4 py-2.5 text-[15px] text-[#55534D]">
        <span>Your fence, finished. Tap a photo to see it big.</span>
        {list.length > 1 && list.length <= 12 ? (
          <span className="flex shrink-0 gap-1.5" aria-hidden>
            {list.map((u, i) => <span key={u} className={`h-2 w-2 rounded-full ${i === at ? "bg-[#111110]" : "bg-[#D8D5CE]"}`} />)}
          </span>
        ) : null}
      </figcaption>
      {big !== null ? <PhotoViewer list={list} start={big} onClose={(i) => { setBig(null); go(i); }} /> : null}
    </figure>
  );
}

/** Full screen, one photo at a time, swiped like the phone's own photos
 * (Alan, 2026-12-10: the photos on the bill were too small to really see).
 * Tap X, the dark edge or Escape to close; it closes on the photo they were
 * looking at. */
function PhotoViewer({ list, start, onClose }: { list: string[]; start: number; onClose: (at: number) => void }) {
  const [at, setAt] = useState(start);
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = strip.current;
    if (el) el.scrollLeft = start * el.clientWidth;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = prev; };
  }, [start]);
  const go = (i: number) => {
    const el = strip.current;
    if (el) el.scrollTo({ left: Math.max(0, Math.min(i, list.length - 1)) * el.clientWidth, behavior: "smooth" });
  };
  const atRef = useRef(at);
  atRef.current = at;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose(atRef.current);
      if (e.key === "ArrowRight") go(atRef.current + 1);
      if (e.key === "ArrowLeft") go(atRef.current - 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]); // eslint-disable-line react-hooks/exhaustive-deps
  const onScroll = () => {
    const el = strip.current;
    if (el && el.clientWidth) setAt(Math.round(el.scrollLeft / el.clientWidth));
  };
  const arrow = "absolute top-1/2 hidden h-12 w-12 -translate-y-1/2 items-center justify-center rounded-full bg-white/90 text-[26px] text-[#111110] shadow sm:flex";
  return (
    <div role="dialog" aria-modal="true" aria-label="Your fence photos" className="fixed inset-0 z-50 flex flex-col bg-black">
      <div className="flex items-center justify-between px-4 pb-2 pt-[max(12px,env(safe-area-inset-top))] text-white">
        <span className="text-[16px] font-semibold">{list.length > 1 ? `${Math.min(at, list.length - 1) + 1} of ${list.length}` : ""}</span>
        <button type="button" aria-label="Close photos" onClick={() => onClose(at)}
          className="flex h-11 w-11 items-center justify-center rounded-full bg-white/15 text-[26px] leading-none text-white">&times;</button>
      </div>
      <div className="relative min-h-0 flex-1">
        <div ref={strip} onScroll={onScroll} className="flex h-full snap-x snap-mandatory overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {list.map((u, i) => (
            <div key={u} className="flex h-full w-full shrink-0 snap-center items-center justify-center" onClick={(e) => { if (e.target === e.currentTarget) onClose(at); }}>
              <img src={u} alt={`Your finished fence, photo ${i + 1} of ${list.length}`} draggable={false}
                loading={Math.abs(i - start) < 2 ? "eager" : "lazy"} className="max-h-full max-w-full object-contain" />
            </div>
          ))}
        </div>
        {at > 0 ? <button type="button" aria-label="Previous photo" onClick={() => go(at - 1)} className={`${arrow} left-4`}>&lsaquo;</button> : null}
        {at < list.length - 1 ? <button type="button" aria-label="Next photo" onClick={() => go(at + 1)} className={`${arrow} right-4`}>&rsaquo;</button> : null}
      </div>
      <p className="px-4 pb-[max(16px,env(safe-area-inset-bottom))] pt-3 text-center text-[15px] text-white/80">
        {list.length > 1 ? "Swipe to see the next photo." : "Your fence, finished."}
      </p>
    </div>
  );
}

const TIP_CHOICES = [2500, 5000, 10000];
function TipPicker({ amount, tipCents, onChange, photos }: { amount: number; tipCents: number; onChange: (c: number) => void; photos: string[] }) {
  const [other, setOther] = useState(false);
  const [typed, setTyped] = useState("");
  const pick = (c: number) => { setOther(false); setTyped(""); onChange(c); };
  const applyTyped = () => {
    const n = Math.round(parseFloat(typed.replace(/[^0-9.]/g, "")) * 100);
    onChange(Number.isFinite(n) && n > 0 ? Math.min(n, 100000) : 0);
  };
  const btn = (on: boolean) => `flex h-14 items-center justify-center rounded-xl text-[17px] font-semibold ring-1 active:scale-[0.98] ${on ? "bg-[#111110] text-white ring-[#111110]" : "bg-white text-[#111110] ring-[#D8D5CE]"}`;
  // "No tip" never gets the black fill: picked, it's just a darker outline.
  const noTip = (on: boolean) => `flex h-14 items-center justify-center rounded-xl bg-white text-[17px] font-semibold text-[#55534D] active:scale-[0.98] ${on ? "ring-2 ring-[#55534D]" : "ring-1 ring-[#D8D5CE]"}`;
  return (
    <section className="mt-7">
      <FencePhotos photos={photos} />
      <p className="text-[17px] font-semibold">Want to thank your crew?</p>
      <p className="mt-1 text-[15px] text-[#55534D]">100% of the tip goes to the crew who did your fence.</p>
      <div className="mt-3 grid grid-cols-2 gap-2.5">
        <button type="button" onClick={() => pick(0)} className={noTip(tipCents === 0 && !other)}>No tip</button>
        {TIP_CHOICES.map((c) => (
          <button key={c} type="button" onClick={() => pick(c)} className={btn(tipCents === c && !other)}>${c / 100}</button>
        ))}
        <button type="button" onClick={() => { setOther(true); onChange(0); }} className={`col-span-2 ${btn(other)}`}>Other amount</button>
      </div>
      {other ? (
        <div className="mt-3 flex gap-2.5">
          <label className="relative flex-1">
            <span className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[17px] font-semibold text-[#55534D]">$</span>
            <input type="text" inputMode="decimal" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Tip amount" aria-label="Tip amount"
              className="h-14 w-full rounded-xl border border-[#D8D5CE] bg-white pl-8 pr-3 text-[17px] font-medium outline-none focus:border-[#111110] focus:ring-1 focus:ring-[#111110]" />
          </label>
          <button type="button" onClick={applyTyped} className="h-14 rounded-xl bg-[#111110] px-6 text-[17px] font-semibold text-white active:scale-[0.98]">Add</button>
        </div>
      ) : null}
      {tipCents ? (
        <p className="mt-3 rounded-xl bg-[#EEF3EC] px-4 py-3 text-[15px] font-medium text-[#2F5137]">
          Thank you! Your crew gets all {formatCurrency(tipCents / 100)}.
        </p>
      ) : null}
      <p className="mt-3 flex justify-between border-t border-[#ECEAE5] pt-3 text-[17px]">
        <span className="text-[#55534D]">{tipCents ? `Bill + ${formatCurrency(tipCents / 100)} tip` : "Your total"}</span>
        <span className="font-semibold tabular-nums">{formatCurrency(amount + tipCents / 100)}</span>
      </p>
    </section>
  );
}

/** The terms over the pay page, so reading them never leaves checkout. */
function TermsSheet({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => { document.body.style.overflow = prev; window.removeEventListener("keydown", onKey); };
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/70 sm:items-center sm:p-4" onClick={onClose}>
      <div className="flex max-h-[92vh] w-full max-w-md flex-col rounded-t-3xl bg-white text-[#111110] shadow-2xl sm:rounded-3xl" onClick={(e) => e.stopPropagation()}>
        <div className="overflow-y-auto p-5">
          <p className="text-[12px] font-bold uppercase tracking-[0.2em] text-[#8C6224]">The fine print, without the fine print</p>
          <h3 className="font-heading text-2xl font-bold leading-tight">Our terms</h3>
          <div className="mt-3 space-y-4 text-[17px] leading-relaxed"><TermsBody /></div>
        </div>
        <div className="border-t border-[#15130F]/10 p-4">
          <button type="button" onClick={onClose} className="h-12 w-full rounded-xl bg-[#111110] text-base font-semibold text-white">Got it</button>
        </div>
      </div>
    </div>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-white text-[#111110]" style={{ fontFamily: SANS }}>
      <div className="mx-auto max-w-md">
        <div className="flex items-center justify-between bg-[#0E0E0D] px-4 py-3">
          <img src="/sterling-logo-dark.png" alt="Sterling Fence Staining" className="h-7 w-auto" draggable={false} />
          <a href={`tel:+1${PHONE.replace(/-/g, "")}`} className="inline-flex h-10 items-center gap-2 rounded-full px-4 text-[14px] font-semibold text-[#111110]" style={{ background: GOLD }}>
            <Phone className="h-4 w-4" /> Call
          </a>
        </div>
        <div className="px-6 pb-8 pt-7"><InAppWarning />{children}</div>
      </div>
    </div>
  );
}

// Facebook, Instagram, Outlook and other apps open links in their own
// built-in browser, where Stripe's page can stay blank (Jeff, 2026-10-16).
const IN_APP = /FBAN|FBAV|FB_IAB|FBIOS|Instagram|Messenger|Line\/|GSA\/|LinkedInApp|Snapchat|Twitter|TikTok|musical_ly|Outlook|; wv\)/i;

function InAppWarning() {
  const [copied, setCopied] = useState(false);
  if (typeof navigator === "undefined" || !IN_APP.test(navigator.userAgent)) return null;
  const android = /Android/i.test(navigator.userAgent);
  const url = window.location.href.replace(/[?&]preview=1/, "");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
    } catch {
      window.prompt("Copy this link, then paste it in Safari or Chrome:", url);
    }
  };
  return (
    <div className="mb-5 rounded-2xl bg-[#FFF7E6] p-4 ring-2 ring-[#C9972F]">
      <p className="text-[17px] font-bold leading-snug">Open this page in {android ? "Chrome" : "Safari"} to pay</p>
      <p className="mt-1 text-[15px] text-[#15130F]/80">
        You're inside another app, and the secure payment page may not load here.
        {android ? " Tap the button below." : " Tap ••• or the share button at the top or bottom, then \u201cOpen in Safari\u201d. Or copy the link and paste it in Safari."}
      </p>
      {android ? (
        <a href={`intent://${url.replace(/^https?:\/\//, "")}#Intent;scheme=https;package=com.android.chrome;end`}
          className="mt-3 flex h-12 w-full items-center justify-center rounded-xl text-[17px] font-bold text-[#15130F]" style={{ background: GOLD }}>Open in Chrome</a>
      ) : null}
      <button type="button" onClick={() => void copy()}
        className="mt-3 flex h-12 w-full items-center justify-center rounded-xl bg-white text-[17px] font-bold ring-1 ring-[#15130F]/20">
        {copied ? "Copied. Now paste it in " + (android ? "Chrome" : "Safari") : "Copy the link"}
      </button>
    </div>
  );
}

function Contact() {
  return (
    <p className="mt-6 text-center text-[15px] text-[#15130F]/75">
      Questions? Call or text <a href={`tel:+1${PHONE.replace(/-/g, "")}`} className="font-bold text-[#15130F] underline underline-offset-2">{PHONE}</a>
    </p>
  );
}
