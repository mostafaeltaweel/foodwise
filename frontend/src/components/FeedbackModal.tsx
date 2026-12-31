import { useState, type FormEvent } from "react";
import { api, ApiError, type FeedbackCategory } from "../lib/api";
import type { Lang } from "../lib/i18n";
import { CheckCircleIcon, CloseIcon } from "./Icons";

interface FeedbackModalProps {
  open: boolean;
  onClose: () => void;
  lang: Lang;
  token: string | null;
  storeId?: string | null;
  householdId?: string | null;
}

const CATEGORIES: Array<{ value: FeedbackCategory; ar: string; en: string }> = [
  { value: "bug", ar: "مشكلة تقنية", en: "Technical bug" },
  { value: "missing_product", ar: "طلب منتج غير متوفر", en: "Missing product" },
  { value: "feature_request", ar: "اقتراح ميزة جديدة", en: "Feature request" },
  { value: "order_issue", ar: "مشكلة في طلب", en: "Order issue" },
  { value: "general", ar: "ملاحظة عامة", en: "General feedback" },
];

export function FeedbackModal({
  open,
  onClose,
  lang,
  token,
  storeId,
  householdId,
}: FeedbackModalProps) {
  const isEn = lang === "en";
  const [category, setCategory] = useState<FeedbackCategory>("general");
  const [rating, setRating] = useState<number>(5);
  const [message, setMessage] = useState("");
  const [contactInfo, setContactInfo] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  if (!open) return null;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (message.trim().length < 3) {
      setError(isEn ? "Please write a short message." : "من فضلك اكتب رسالة قصيرة (3 أحرف على الأقل).");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.submitFeedback(
        {
          store_id: storeId || null,
          household_id: householdId || null,
          category,
          rating,
          message: message.trim(),
          page_path: typeof window !== "undefined" ? window.location.pathname : "/",
          contact_info: contactInfo.trim() || null,
        },
        token,
      );
      setDone(true);
      setMessage("");
      setContactInfo("");
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : isEn
            ? "Could not send feedback right now."
            : "تعذر إرسال الملاحظة حاليًا. حاول مرة أخرى.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 p-0 backdrop-blur-xs sm:items-center sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-t-3xl bg-white p-5 shadow-xl sm:rounded-3xl sm:p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="text-lg font-extrabold text-ink">
              {isEn ? "Send Feedback / Report Issue" : "رأيك أو الإبلاغ عن مشكلة"}
            </h2>
            <p className="text-xs text-muted">
              {isEn
                ? "Reaches the store admin team directly."
                : "تصل رسالتك مباشرة لفريق إدارة المتجر."}
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              setDone(false);
              onClose();
            }}
            className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:bg-canvas"
            aria-label={isEn ? "Close" : "إغلاق"}
          >
            <CloseIcon className="h-4 w-4" />
          </button>
        </div>

        {done ? (
          <div className="space-y-4 py-6 text-center">
            <CheckCircleIcon className="mx-auto h-12 w-12 text-safe" />
            <h3 className="text-base font-extrabold text-ink">
              {isEn ? "Thank you! Feedback received." : "شكرًا لك! تم استلام رسالتك بنجاح."}
            </h3>
            <button
              type="button"
              onClick={() => {
                setDone(false);
                onClose();
              }}
              className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white"
            >
              {isEn ? "Done" : "حسنًا"}
            </button>
          </div>
        ) : (
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3.5 text-sm">
            <div className="flex flex-wrap gap-1.5">
              {CATEGORIES.map((c) => (
                <button
                  key={c.value}
                  type="button"
                  onClick={() => setCategory(c.value)}
                  className={`rounded-full px-3 py-1.5 text-xs font-bold transition ${
                    category === c.value
                      ? "bg-brand text-white"
                      : "border bg-canvas/60 text-muted hover:border-brand/40"
                  }`}
                >
                  {isEn ? c.en : c.ar}
                </button>
              ))}
            </div>

            <div className="flex items-center justify-between rounded-xl border bg-canvas/40 px-3 py-2">
              <span className="text-xs font-bold text-muted">
                {isEn ? "Experience rating" : "تقييمك للتجربة"}
              </span>
              <div className="flex gap-1">
                {[1, 2, 3, 4, 5].map((n) => (
                  <button
                    key={n}
                    type="button"
                    onClick={() => setRating(n)}
                    className={`h-8 w-8 rounded-lg text-sm font-bold ${
                      n <= rating ? "bg-brand/15 text-brand" : "text-muted/40"
                    }`}
                    aria-label={`${n}/5`}
                  >
                    ★
                  </button>
                ))}
              </div>
            </div>

            <textarea
              required
              rows={4}
              maxLength={1500}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder={
                isEn
                  ? "Describe the issue, product you want, or suggestion..."
                  : "اكتب المشكلة أو المنتج الذي تبحث عنه أو اقتراحك..."
              }
              className="w-full rounded-xl border px-3 py-2.5 text-sm focus:border-brand focus:outline-none"
            />

            <input
              type="text"
              maxLength={120}
              value={contactInfo}
              onChange={(e) => setContactInfo(e.target.value)}
              placeholder={
                isEn
                  ? "Phone or email (optional, for follow-up)"
                  : "رقم هاتف أو بريد للمتابعة (اختياري)"
              }
              className="min-h-10 w-full rounded-xl border px-3 text-xs focus:border-brand focus:outline-none"
            />

            {error && (
              <div className="rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-xs font-semibold text-danger">
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={busy}
              className="min-h-11 w-full rounded-xl bg-brand text-sm font-extrabold text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {busy ? "…" : isEn ? "Send Feedback" : "إرسال الملاحظة"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
