// Shown instead of any way to pay once a bank payment has started. It takes
// days to clear, and the old words ("We haven't seen your payment yet, your
// payment link still works") had a customer pay the same bill twice
// (2026-12-13).
import { Check } from "lucide-react";
import { formatCurrency } from "@/lib/utils";

export function BankClearing({ firstName, amount }: { firstName?: string; amount: number }) {
  return (
    <div role="status">
      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-[#2F5137] text-white"><Check className="h-7 w-7" /></span>
      <h1 className="mt-5 text-[32px] font-normal leading-[1.1]" style={{ fontFamily: "'Instrument Serif', Georgia, 'Times New Roman', serif" }}>
        {firstName ? `Thank you, ${firstName}. ` : "Thank you. "}We got your bank payment.
      </h1>
      <p className="mt-4 text-[18px] font-semibold leading-snug">You don&rsquo;t need to do anything else. Please don&rsquo;t pay again.</p>
      <p className="mt-3 text-[16px] leading-relaxed text-[#55534D]">
        Bank payments take a few business days to clear. Your {formatCurrency(amount)} bill is on hold until then, and we&rsquo;ll reach out if anything goes wrong.
      </p>
      <p className="mt-6 text-[16px] text-[#55534D]">Questions? Call or text us.</p>
      <a href="tel:+13465897877" className="mt-2 flex h-14 w-full items-center justify-center rounded-xl bg-[#111110] text-[17px] font-semibold text-white">Call 346-589-7877</a>
    </div>
  );
}
