import { useState } from "react";
import {
  api,
  ApiError,
  type AppErrorLogEntry,
  type AuditLogEntry,
  type CustomerFeedbackEntry,
  type FeedbackStatus,
  type TransactionLogEntry,
} from "../../lib/api";
import { downloadExcelCsv } from "../../lib/csvExport";
import type { Lang } from "../../lib/i18n";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  auditLogs: AuditLogEntry[];
  transactions: TransactionLogEntry[];
  errorLogs: AppErrorLogEntry[];
  feedbackList: CustomerFeedbackEntry[];
  onRefresh: () => Promise<void>;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

export function AdminMonitoringSection({
  lang,
  token,
  storeId,
  auditLogs,
  transactions,
  errorLogs,
  feedbackList,
  onRefresh,
  onNotice,
}: Props) {
  const isEn = lang === "en";
  const [sub, setSub] = useState<"audit" | "transactions" | "errors" | "feedback">("transactions");
  const [txFilter, setTxFilter] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [noteDrafts, setNoteDrafts] = useState<Record<string, string>>({});
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});

  const filteredTx = transactions.filter((t) =>
    !txFilter.trim() ? true : t.event_type.toLowerCase().includes(txFilter.trim().toLowerCase()),
  );

  const handleResolveError = async (err: AppErrorLogEntry) => {
    setBusy(`err-${err.id}`);
    try {
      await api.resolveAdminErrorLog(storeId, err.id, token, !err.is_resolved);
      await onRefresh();
    } catch (e) {
      onNotice({ tone: "danger", text: e instanceof ApiError ? e.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handlePurgeOld = async () => {
    setBusy("purge");
    try {
      const res = await api.purgeAdminErrorLogs(storeId, token, 30);
      onNotice({
        tone: "ok",
        text: isEn ? `Purged ${res.deleted} logs older than 30 days.` : `تم حذف ${res.deleted} سجل أقدم من 30 يومًا.`,
      });
      await onRefresh();
    } catch (e) {
      onNotice({ tone: "danger", text: e instanceof ApiError ? e.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleFeedbackUpdate = async (fb: CustomerFeedbackEntry, status: FeedbackStatus) => {
    setBusy(`fb-${fb.id}`);
    try {
      await api.updateAdminFeedback(
        storeId,
        fb.id,
        { status, admin_note: noteDrafts[fb.id] ?? fb.admin_note ?? "" },
        token,
      );
      onNotice({ tone: "ok", text: isEn ? "Feedback updated." : "تم تحديث حالة الملاحظة." });
      await onRefresh();
    } catch (e) {
      onNotice({ tone: "danger", text: e instanceof ApiError ? e.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleFeedbackReply = async (fb: CustomerFeedbackEntry) => {
    const replyText = (replyDrafts[fb.id] ?? "").trim();
    if (!replyText) return;
    setBusy(`fb-reply-${fb.id}`);
    try {
      await api.updateAdminFeedback(
        storeId,
        fb.id,
        {
          status: "resolved",
          admin_note: noteDrafts[fb.id] ?? fb.admin_note ?? "",
          admin_reply: replyText,
          send_notification: true,
        },
        token,
      );
      setReplyDrafts((p) => ({ ...p, [fb.id]: "" }));
      onNotice({
        tone: "ok",
        text: isEn
          ? "Reply sent to the customer's notifications!"
          : "تم إرسال الرد وإشعار العميل به بنجاح!",
      });
      await onRefresh();
    } catch (e) {
      onNotice({ tone: "danger", text: e instanceof ApiError ? e.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const unresolvedCount = errorLogs.filter((e) => !e.is_resolved).length;
  const newFbCount = feedbackList.filter((f) => f.status === "new").length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-1.5 rounded-2xl border bg-white p-1.5">
        {(
          [
            { key: "transactions", ar: `المعاملات والعملاء (${transactions.length})`, en: `Activity (${transactions.length})` },
            { key: "errors", ar: `الأخطاء (${unresolvedCount})`, en: `Errors (${unresolvedCount})` },
            { key: "feedback", ar: `آراء العملاء (${newFbCount} جديد)`, en: `Feedback (${newFbCount} new)` },
            { key: "audit", ar: `سجل التدقيق (${auditLogs.length})`, en: `Audit (${auditLogs.length})` },
          ] as const
        ).map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => setSub(item.key)}
            className={`min-h-9 rounded-xl px-3.5 text-xs font-extrabold ${
              sub === item.key ? "bg-brand text-white" : "text-muted hover:text-ink"
            }`}
          >
            {isEn ? item.en : item.ar}
          </button>
        ))}
      </div>

      {sub === "transactions" && (
        <section className="fw-card space-y-3 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Customer Signups & App Transactions" : "سجل تسجيل العملاء وحركات التطبيق"}
            </h3>
            <div className="flex flex-wrap gap-2">
              <input
                value={txFilter}
                onChange={(e) => setTxFilter(e.target.value)}
                placeholder={isEn ? "Filter e.g. customer.signup, order..." : "تصفية: customer.signup, order..."}
                className="min-h-9 rounded-xl border px-3 text-xs"
              />
              <button
                type="button"
                onClick={() =>
                  downloadExcelCsv(
                    "foodwise-transactions.csv",
                    ["Date", "Event", "User", "Order ID", "Details"],
                    filteredTx.map((t) => [t.created_at, t.event_type, t.user_name ?? "", t.order_id ?? "", JSON.stringify(t.details_json)]),
                  )
                }
                className="min-h-9 rounded-xl border bg-white px-3 text-xs font-bold hover:bg-canvas"
              >
                {isEn ? "Export CSV" : "تحميل CSV"}
              </button>
            </div>
          </div>
          {filteredTx.length === 0 ? (
            <p className="text-muted">{isEn ? "No activity entries yet." : "لا توجد حركات مسجلة بعد."}</p>
          ) : (
            <div className="space-y-2">
              {filteredTx.map((t) => (
                <div key={t.id} className="rounded-xl border bg-canvas/35 px-3 py-2">
                  <div className="flex flex-wrap justify-between gap-2">
                    <span className="font-extrabold text-ink">
                      {t.event_type} {t.user_name ? `· ${t.user_name}` : ""}
                    </span>
                    <span className="text-[10px] text-muted">
                      {new Date(t.created_at).toLocaleString()}
                    </span>
                  </div>
                  {Object.keys(t.details_json || {}).length > 0 && (
                    <pre className="mt-1 overflow-x-auto text-[10px] text-muted">
                      {JSON.stringify(t.details_json)}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {sub === "errors" && (
        <section className="fw-card space-y-3 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Backend & Frontend Error Logs" : "سجل أخطاء السيرفر والمتصفح"}
            </h3>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() =>
                  downloadExcelCsv(
                    "foodwise-error-logs.csv",
                    ["Date", "Source", "Severity", "Endpoint", "HTTP Status", "Code", "Message", "Resolved"],
                    errorLogs.map((e) => [e.created_at, e.source, e.severity, e.endpoint_or_path, e.http_status ?? "", e.error_code ?? "", e.message, e.is_resolved]),
                  )
                }
                className="rounded-lg border bg-white px-3 py-1.5 font-bold hover:bg-canvas"
              >
                {isEn ? "Export CSV" : "تحميل CSV"}
              </button>
              <button
                type="button"
                disabled={busy === "purge"}
                onClick={() => void handlePurgeOld()}
                className="rounded-lg border px-3 py-1.5 font-bold text-muted hover:bg-canvas"
              >
                {isEn ? "Purge >30d" : "تنظيف الأقدم من 30 يوم"}
              </button>
            </div>
          </div>
          {errorLogs.length === 0 ? (
            <p className="text-safe font-semibold">
              {isEn ? "Zero recorded errors! Everything looks healthy." : "لا توجد أخطاء مسجلة! النظام يعمل بسلاسة."}
            </p>
          ) : (
            <div className="space-y-2">
              {errorLogs.map((err) => (
                <div
                  key={err.id}
                  className={`rounded-xl border p-3 ${err.is_resolved ? "bg-canvas/30 opacity-65" : "border-danger/30 bg-danger-soft/30"}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="rounded-full bg-ink px-2 py-0.5 text-[10px] font-bold text-white">
                        {err.source}
                      </span>
                      <span className="font-extrabold text-ink">{err.endpoint_or_path}</span>
                      {err.http_status && (
                        <span className="text-danger font-bold">HTTP {err.http_status}</span>
                      )}
                    </div>
                    <button
                      type="button"
                      disabled={busy === `err-${err.id}`}
                      onClick={() => void handleResolveError(err)}
                      className="rounded-lg border bg-white px-2.5 py-1 font-bold"
                    >
                      {err.is_resolved ? (isEn ? "Reopen" : "إعادة فتح") : isEn ? "Mark Resolved" : "تم الحل"}
                    </button>
                  </div>
                  <p className="mt-1 font-semibold text-danger">{err.message}</p>
                  <span className="text-[10px] text-muted">
                    {new Date(err.created_at).toLocaleString()}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {sub === "feedback" && (
        <section className="fw-card space-y-3 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Customer Feedback Inbox" : "صندوق آراء وملاحظات العملاء"}
            </h3>
            <button
              type="button"
              onClick={() =>
                downloadExcelCsv(
                  "foodwise-feedback.csv",
                  ["Date", "Category", "Rating", "User", "Contact", "Page", "Status", "Message", "Admin Note"],
                  feedbackList.map((f) => [f.created_at, f.category, f.rating ?? "", f.user_name ?? "", f.contact_info ?? "", f.page_path ?? "", f.status, f.message, f.admin_note ?? ""]),
                )
              }
              className="rounded-lg border bg-white px-3 py-1.5 font-bold hover:bg-canvas"
            >
              {isEn ? "Export CSV" : "تحميل CSV"}
            </button>
          </div>
          {feedbackList.length === 0 ? (
            <p className="text-muted">
              {isEn ? "No feedback received yet." : "لا توجد رسائل عملاء حتى الآن."}
            </p>
          ) : (
            <div className="space-y-3">
              {feedbackList.map((fb) => (
                <div key={fb.id} className="space-y-2 rounded-2xl border bg-canvas/30 p-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded-full bg-brand-soft px-2.5 py-0.5 font-extrabold text-brand">
                        {fb.category}
                      </span>
                      {fb.rating && <span className="font-bold text-brand">{"★".repeat(fb.rating)}</span>}
                      <span className="font-bold text-ink">{fb.user_name || (isEn ? "Guest" : "زائر")}</span>
                      {fb.contact_info && <span className="text-muted">({fb.contact_info})</span>}
                    </div>
                    <span className="text-[10px] text-muted">
                      {new Date(fb.created_at).toLocaleString()} · {fb.page_path || "/"}
                    </span>
                  </div>
                  <p className="text-sm font-semibold text-ink">{fb.message}</p>
                  {fb.admin_reply && (
                    <div className="rounded-xl border border-safe/30 bg-safe-soft/45 px-3 py-2 text-xs">
                      <span className="font-extrabold text-safe">
                        {isEn ? "Reply sent to customer:" : "الرد المُرسل للعميل:"}{" "}
                      </span>
                      <span className="text-ink">{fb.admin_reply}</span>
                    </div>
                  )}
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    <input
                      value={replyDrafts[fb.id] ?? ""}
                      onChange={(e) => setReplyDrafts((p) => ({ ...p, [fb.id]: e.target.value }))}
                      placeholder={
                        isEn
                          ? "Reply to customer (sent to their notifications)..."
                          : "رد للعميل (يصل في إشعاراته)..."
                      }
                      className="min-h-9 flex-1 rounded-lg border border-brand/35 bg-white px-2.5"
                    />
                    <button
                      type="button"
                      disabled={busy === `fb-reply-${fb.id}` || !(replyDrafts[fb.id] ?? "").trim()}
                      onClick={() => void handleFeedbackReply(fb)}
                      className="min-h-9 rounded-lg bg-brand px-3.5 text-xs font-extrabold text-white hover:bg-brand-hover disabled:opacity-40"
                    >
                      {busy === `fb-reply-${fb.id}`
                        ? "…"
                        : isEn
                          ? "Send Reply"
                          : "إرسال الرد للعميل"}
                    </button>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={noteDrafts[fb.id] ?? fb.admin_note ?? ""}
                      onChange={(e) => setNoteDrafts((p) => ({ ...p, [fb.id]: e.target.value }))}
                      placeholder={isEn ? "Internal admin note..." : "ملاحظة إدارية داخلية..."}
                      className="min-h-9 flex-1 rounded-lg border bg-white px-2.5"
                    />
                    {(["in_review", "resolved", "dismissed"] as FeedbackStatus[]).map((st) => (
                      <button
                        key={st}
                        type="button"
                        disabled={busy === `fb-${fb.id}`}
                        onClick={() => void handleFeedbackUpdate(fb, st)}
                        className={`rounded-lg px-2.5 py-1.5 font-bold ${
                          fb.status === st ? "bg-ink text-white" : "border bg-white text-muted hover:text-ink"
                        }`}
                      >
                        {st === "in_review"
                          ? isEn ? "Reviewing" : "قيد المراجعة"
                          : st === "resolved"
                            ? isEn ? "Resolved" : "تم الحل"
                            : isEn ? "Dismiss" : "تجاهل"}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {sub === "audit" && (
        <section className="fw-card space-y-2 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? `Immutable Audit Log (${auditLogs.length})` : `سجل التدقيق غير القابل للتعديل (${auditLogs.length})`}
            </h3>
            <button
              type="button"
              onClick={() =>
                downloadExcelCsv(
                  "foodwise-audit-log.csv",
                  ["Date", "Action", "Role", "Entity Type", "Entity ID", "After JSON"],
                  auditLogs.map((l) => [l.created_at, l.action, l.actor_role ?? "", l.entity_type, l.entity_id ?? "", JSON.stringify(l.after_json ?? {})]),
                )
              }
              className="rounded-lg border bg-white px-3 py-1.5 font-bold hover:bg-canvas"
            >
              {isEn ? "Export CSV" : "تحميل CSV"}
            </button>
          </div>
          {auditLogs.map((log) => (
            <div key={log.id} className="rounded-xl border bg-canvas/35 px-3 py-2">
              <div className="flex flex-wrap justify-between gap-2">
                <span className="font-extrabold text-ink">{log.action}</span>
                <span className="text-[10px] text-muted">
                  {log.actor_role} · {new Date(log.created_at).toLocaleString()}
                </span>
              </div>
              {log.after_json && (
                <pre className="mt-1 overflow-x-auto text-[10px] text-muted">
                  {JSON.stringify(log.after_json)}
                </pre>
              )}
            </div>
          ))}
        </section>
      )}
    </div>
  );
}
