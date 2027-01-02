import { useCallback, useEffect, useRef, useState } from "react";
import type { RealtimeChannel } from "@supabase/supabase-js";
import {
  api,
  ApiError,
  type DeliveryFailureReason,
  type DriverAssignment,
  type PodMethod,
  type StaffMembership,
} from "./lib/api";
import type { Lang } from "./lib/i18n";
import { getAllowedPortals } from "./lib/rbac";
import { uploadPodPhoto } from "./lib/mediaUpload";
import { supabase } from "./lib/supabase";
import { LockIcon, ShieldCheckIcon } from "./components/Icons";

interface Props {
  lang: Lang;
  token: string | null;
  memberships: StaffMembership[];
  onToggleLang: () => void;
  onNavigate: (path: "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin") => void;
  onOpenAccount: () => void;
}

const FAIL_REASONS: Array<{ value: DeliveryFailureReason; ar: string; en: string }> = [
  { value: "customer_unreachable", ar: "العميل لم يرد على الهاتف", en: "Customer unreachable" },
  { value: "wrong_address", ar: "العنوان غير دقيق", en: "Wrong address" },
  { value: "customer_refused", ar: "العميل رفض الاستلام", en: "Customer refused" },
  { value: "cash_unavailable", ar: "الكاش غير متوفر", en: "Cash unavailable" },
  { value: "damaged_in_transit", ar: "تلف أثناء النقل", en: "Damaged in transit" },
  { value: "other", ar: "سبب آخر", en: "Other" },
];

export function DriverPortal({
  lang,
  token,
  memberships,
  onToggleLang,
  onNavigate,
  onOpenAccount,
}: Props) {
  const isEn = lang === "en";
  const hasDriverAccess = memberships.some(
    (m) =>
      m.is_active &&
      ["delivery_driver", "dispatch_manager", "store_admin"].includes(m.role_template),
  );
  const portals = getAllowedPortals(memberships);

  const [assignments, setAssignments] = useState<DriverAssignment[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);

  const [otpDrafts, setOtpDrafts] = useState<Record<string, string>>({});
  const [failModal, setFailModal] = useState<DriverAssignment | null>(null);
  const [failReason, setFailReason] = useState<DeliveryFailureReason>("customer_unreachable");
  const [failNotes, setFailNotes] = useState("");
  const [gpsStatus, setGpsStatus] = useState<string | null>(null);

  const activeWatchRef = useRef<number | null>(null);
  const channelRef = useRef<RealtimeChannel | null>(null);
  const lastPingSentRef = useRef<number>(0);

  const loadAssignments = useCallback(async () => {
    if (!token || !hasDriverAccess) return;
    setLoading(true);
    try {
      setAssignments(await api.driverAssignments(token));
    } catch (err) {
      setNotice({
        tone: "danger",
        text: err instanceof ApiError ? err.message : isEn ? "Failed to load assignments" : "تعذر تحميل مهام التوصيل",
      });
    } finally {
      setLoading(false);
    }
  }, [hasDriverAccess, isEn, token]);

  useEffect(() => {
    void loadAssignments();
  }, [loadAssignments]);

  // Stop live GPS broadcast when unmounting or leaving en_route
  const stopGpsBroadcast = useCallback(() => {
    if (activeWatchRef.current !== null && "geolocation" in navigator) {
      navigator.geolocation.clearWatch(activeWatchRef.current);
      activeWatchRef.current = null;
    }
    if (channelRef.current && supabase) {
      void supabase.removeChannel(channelRef.current);
      channelRef.current = null;
    }
  }, []);

  const activeEnRoute = assignments.find((a) => a.status === "en_route") ?? null;

  const pushPing = useCallback(
    async (assignment: DriverAssignment, lat: number, lng: number, accuracy?: number) => {
      if (!token) return;
      // 1) Broadcast on Private Realtime Channel (smooth live update for customer & dispatch)
      if (supabase) {
        if (!channelRef.current) {
          const ch = supabase.channel(`order-tracking:${assignment.order_id}`, {
            config: { private: true },
          });
          ch.subscribe();
          channelRef.current = ch;
        }
        void channelRef.current.send({
          type: "broadcast",
          event: "driver_location",
          payload: { lat, lng, ts: Date.now() },
        });
      }
      // 2) Throttled DB checkpoint (every 25s)
      const nowMs = Date.now();
      if (nowMs - lastPingSentRef.current >= 25_000 || lastPingSentRef.current === 0) {
        lastPingSentRef.current = nowMs;
        await api.driverPing(
          assignment.id,
          { lat, lng, accuracy_m: accuracy && Number.isFinite(accuracy) ? accuracy : undefined },
          token,
        );
      }
      setGpsStatus(`${lat.toFixed(5)}, ${lng.toFixed(5)}`);
    },
    [token],
  );

  useEffect(() => {
    if (!activeEnRoute) {
      stopGpsBroadcast();
      return;
    }
    if (!("geolocation" in navigator)) return;
    activeWatchRef.current = navigator.geolocation.watchPosition(
      (pos) => {
        void pushPing(
          activeEnRoute,
          pos.coords.latitude,
          pos.coords.longitude,
          pos.coords.accuracy,
        ).catch(() => undefined);
      },
      () => undefined,
      { enableHighAccuracy: true, maximumAge: 15_000, timeout: 10_000 },
    );
    return () => stopGpsBroadcast();
  }, [activeEnRoute?.id, pushPing, stopGpsBroadcast]);

  const handleManualGpsPing = async (assignment: DriverAssignment) => {
    setBusy(`ping-${assignment.id}`);
    setNotice(null);
    lastPingSentRef.current = 0; // allow immediate checkpoint
    const sendFallback = async () => {
      await pushPing(assignment, 30.0444, 31.2357);
      setNotice({
        tone: "warn",
        text: isEn
          ? "Browser GPS unavailable — sent Cairo demo checkpoint (30.0444, 31.2357)."
          : "موقع الجهاز غير متاح — تم إرسال نقطة موقع القاهرة التجريبية (30.0444, 31.2357).",
      });
    };
    try {
      if ("geolocation" in navigator) {
        await new Promise<void>((resolve, reject) => {
          navigator.geolocation.getCurrentPosition(
            (pos) => {
              void pushPing(assignment, pos.coords.latitude, pos.coords.longitude, pos.coords.accuracy)
                .then(() => {
                  setNotice({ tone: "ok", text: isEn ? "Live GPS updated!" : "تم تحديث موقعك المباشر!" });
                  resolve();
                })
                .catch(reject);
            },
            () => {
              void sendFallback().then(resolve).catch(reject);
            },
            { timeout: 6000 },
          );
        });
      } else {
        await sendFallback();
      }
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "GPS Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleStart = async (a: DriverAssignment) => {
    if (!token) return;
    setBusy(`start-${a.id}`);
    setNotice(null);
    try {
      await api.driverStartRoute(a.id, token);
      setNotice({ tone: "ok", text: isEn ? "Route started! Live GPS enabled." : "بدأت الرحلة وتفعيل التتبع المباشر!" });
      await loadAssignments();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleArrived = async (a: DriverAssignment) => {
    if (!token) return;
    setBusy(`arrive-${a.id}`);
    setNotice(null);
    try {
      stopGpsBroadcast();
      await api.driverMarkArrived(a.id, token);
      setNotice({
        tone: "ok",
        text: isEn
          ? "GPS stopped. 4-digit OTP sent to customer!"
          : "تم إيقاف البث المباشر وإرسال كود التسليم (OTP) للعميل!",
      });
      await loadAssignments();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleCompleteOtp = async (a: DriverAssignment) => {
    if (!token) return;
    const code = (otpDrafts[a.id] ?? "").replace(/\D/g, "").slice(0, 4);
    if (code.length !== 4) {
      setNotice({ tone: "warn", text: isEn ? "Enter the 4-digit OTP from the customer." : "أدخل كود التسليم المكون من 4 أرقام." });
      return;
    }
    setBusy(`otp-${a.id}`);
    setNotice(null);
    try {
      await api.driverCompleteDelivery(
        a.id,
        { pod_method: "otp", otp_code: code, collected_cod_egp: a.payment_method === "cod" ? a.payable_total_egp : undefined },
        token,
      );
      setNotice({ tone: "ok", text: isEn ? "Order delivered successfully!" : "تم تأكيد التسليم بنجاح! 🎉" });
      await loadAssignments();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
      await loadAssignments();
    } finally {
      setBusy(null);
    }
  };

  const handlePhotoPod = async (a: DriverAssignment, method: PodMethod, file: File) => {
    if (!token) return;
    setBusy(`photo-${a.id}`);
    setNotice(null);
    try {
      const url = await uploadPodPhoto(a.store_id, a.order_id, file);
      await api.driverCompleteDelivery(
        a.id,
        { pod_method: method, pod_photo_url: url, collected_cod_egp: a.payment_method === "cod" ? a.payable_total_egp : undefined },
        token,
      );
      setNotice({ tone: "ok", text: isEn ? "Photo PoD uploaded & order delivered!" : "تم رفع صورة التسليم وإغلاق الطلب!" });
      await loadAssignments();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof Error ? err.message : "Upload failed" });
    } finally {
      setBusy(null);
    }
  };

  const handleFailSubmit = async () => {
    if (!token || !failModal) return;
    setBusy(`fail-${failModal.id}`);
    setNotice(null);
    try {
      stopGpsBroadcast();
      await api.driverFailDelivery(
        failModal.id,
        { reason: failReason, notes: failNotes.trim() || null },
        token,
      );
      setFailModal(null);
      setFailNotes("");
      setNotice({ tone: "warn", text: isEn ? "Delivery failure logged." : "تم تسجيل تعذّر التسليم وإخطار المتجر." });
      await loadAssignments();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-2xl flex-col space-y-4 px-4 pt-4 pb-16">
      <header className="rounded-3xl bg-gradient-to-l from-[#182230] to-[#F96302] p-5 text-white shadow-md">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-extrabold">Driver & OTP</h1>
            {gpsStatus && (
              <p className="mt-0.5 text-[11px] font-bold text-white/90">GPS: {gpsStatus}</p>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            <button type="button" onClick={() => onNavigate("/")} className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold">
              {isEn ? "Store" : "العميل"}
            </button>
            {portals.picker && (
              <button type="button" onClick={() => onNavigate("/picker")} className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold">
                Picker
              </button>
            )}
            {portals.dispatch && (
              <button type="button" onClick={() => onNavigate("/dispatch")} className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold">
                Dispatch
              </button>
            )}
            {portals.pos && (
              <button type="button" onClick={() => onNavigate("/pos")} className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold">
                POS
              </button>
            )}
            {portals.admin && (
              <button type="button" onClick={() => onNavigate("/admin")} className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold">
                BI&Admin
              </button>
            )}
            <button type="button" onClick={onToggleLang} className="min-h-9 rounded-xl border border-white/30 bg-white/15 px-3 text-xs font-extrabold">
              {isEn ? "AR" : "EN"}
            </button>
          </div>
        </div>
      </header>

      {notice && (
        <div
          className={`rounded-2xl border px-4 py-3 text-sm font-semibold ${
            notice.tone === "ok"
              ? "border-safe/30 bg-safe-soft text-safe"
              : notice.tone === "warn"
                ? "border-brand/30 bg-brand-soft text-brand"
                : "border-danger/30 bg-danger-soft text-danger"
          }`}
        >
          {notice.text}
        </div>
      )}

      {!token ? (
        <section className="fw-card space-y-4 p-8 text-center">
          <LockIcon className="mx-auto h-10 w-10 text-brand" />
          <button type="button" onClick={onOpenAccount} className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white">
            {isEn ? "Sign In" : "تسجيل الدخول"}
          </button>
        </section>
      ) : !hasDriverAccess ? (
        <section className="fw-card space-y-4 p-8 text-center">
          <ShieldCheckIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-base font-extrabold text-ink">
            {isEn ? "Driver staff role required" : "يتطلب حساب مندوب أو إدارة متجر"}
          </h2>
        </section>
      ) : (
        <>
          <div className="flex justify-end">
            <button type="button" disabled={loading} onClick={() => void loadAssignments()} className="min-h-9 rounded-xl bg-ink px-4 text-xs font-bold text-white">
              {isEn ? "Refresh Tasks" : "تحديث المهام"}
            </button>
          </div>

          {assignments.length === 0 ? (
            <div className="fw-card p-8 text-center text-sm text-muted">
              {isEn ? "No assigned deliveries right now." : "لا توجد طلبات مُسندة إليك حاليًا."}
            </div>
          ) : (
            <div className="space-y-4">
              {assignments.map((a) => (
                <article key={a.id} className="fw-card space-y-3 p-4 sm:p-5">
                  <div className="flex items-start justify-between gap-2 border-b pb-3">
                    <div>
                      <span className="font-mono text-sm font-extrabold text-ink">{a.order_number}</span>
                      <div className="mt-1 flex flex-wrap gap-1.5">
                        <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-[11px] font-bold text-brand">
                          {a.status}
                        </span>
                        <span className="rounded-full bg-canvas px-2.5 py-0.5 text-[11px] font-bold text-ink">
                          {a.payment_method.toUpperCase()} · {a.payable_total_egp} {isEn ? "EGP" : "ج.م"}
                        </span>
                      </div>
                    </div>
                    <span className="text-xs font-bold text-muted">{a.items_count} {isEn ? "items" : "صنف"}</span>
                  </div>

                  {/* Egyptian Address Card */}
                  <div className="space-y-1 rounded-2xl bg-canvas/65 p-3.5 text-xs">
                    <p className="font-extrabold text-ink">
                      📍 {a.district || "—"} — {a.street || "—"}
                    </p>
                    <p className="text-muted">
                      {isEn ? "Bldg" : "عقار"} {a.building || "—"}
                      {a.floor ? ` · ${isEn ? "Floor" : "دور"} ${a.floor}` : ""}
                      {a.apartment ? ` · ${isEn ? "Apt" : "شقة"} ${a.apartment}` : ""}
                    </p>
                    {a.landmark && <p className="text-muted">🏁 {a.landmark}</p>}
                    <div className="flex flex-wrap gap-2 pt-2">
                      <a
                        href={a.google_maps_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex min-h-10 flex-1 items-center justify-center rounded-xl bg-ink px-3 text-xs font-extrabold text-white"
                      >
                        🗺️ {isEn ? "Open Google Maps" : "الملاحة عبر Google Maps"}
                      </a>
                      {a.phone && (
                        <a
                          href={`tel:${a.phone}`}
                          className="inline-flex min-h-10 items-center justify-center rounded-xl border bg-white px-4 text-xs font-extrabold text-ink"
                          dir="ltr"
                        >
                          📞 {a.phone}
                        </a>
                      )}
                    </div>
                  </div>

                  {/* Step Actions */}
                  {a.status === "assigned" && (
                    <button
                      type="button"
                      disabled={busy === `start-${a.id}`}
                      onClick={() => void handleStart(a)}
                      className="min-h-12 w-full rounded-xl bg-brand text-sm font-extrabold text-white"
                    >
                      {isEn ? "Start Delivery Route" : "بدء الرحلة وتفعيل GPS"}
                    </button>
                  )}

                  {a.status === "en_route" && (
                    <div className="space-y-2">
                      <div className="grid grid-cols-2 gap-2">
                        <button
                          type="button"
                          disabled={busy === `ping-${a.id}`}
                          onClick={() => void handleManualGpsPing(a)}
                          className="min-h-11 rounded-xl border border-brand/35 bg-brand-soft text-xs font-extrabold text-brand"
                        >
                          {busy === `ping-${a.id}` ? "…" : isEn ? "Update My GPS" : "تحديث موقعي الآن"}
                        </button>
                        <button
                          type="button"
                          disabled={busy === `arrive-${a.id}`}
                          onClick={() => void handleArrived(a)}
                          className="min-h-11 rounded-xl bg-safe text-xs font-extrabold text-white"
                        >
                          {isEn ? "Arrived at Door" : "وصلت للباب (إرسال OTP)"}
                        </button>
                      </div>
                      <button
                        type="button"
                        onClick={() => setFailModal(a)}
                        className="min-h-10 w-full rounded-xl border border-danger/35 text-xs font-bold text-danger"
                      >
                        {isEn ? "Report Delivery Failed" : "تعذّر التسليم"}
                      </button>
                    </div>
                  )}

                  {a.status === "arrived_at_door" && (
                    <div className="space-y-3 rounded-2xl border border-safe/35 bg-safe-soft/45 p-3.5">
                      <p className="text-xs font-extrabold text-safe">
                        {isEn
                          ? `At door — GPS stopped. Enter customer 4-digit OTP (attempts: ${a.otp_attempts}/3)`
                          : `تم إيقاف البث المباشر! أدخل كود التسليم من العميل (المحاولات: ${a.otp_attempts}/3)`}
                      </p>
                      <div className="flex gap-2">
                        <input
                          dir="ltr"
                          inputMode="numeric"
                          maxLength={4}
                          placeholder="0000"
                          value={otpDrafts[a.id] ?? ""}
                          onChange={(e) =>
                            setOtpDrafts((p) => ({
                              ...p,
                              [a.id]: e.target.value.replace(/\D/g, "").slice(0, 4),
                            }))
                          }
                          className="min-h-12 flex-1 rounded-xl border bg-white px-4 text-center font-mono text-xl font-extrabold tracking-widest"
                        />
                        <button
                          type="button"
                          disabled={busy === `otp-${a.id}`}
                          onClick={() => void handleCompleteOtp(a)}
                          className="min-h-12 rounded-xl bg-safe px-5 text-xs font-extrabold text-white"
                        >
                          {busy === `otp-${a.id}` ? "…" : isEn ? "Verify & Deliver" : "تأكيد التسليم"}
                        </button>
                      </div>
                      <div className="flex flex-wrap gap-2 text-xs">
                        <label className="flex min-h-9 flex-1 cursor-pointer items-center justify-center rounded-xl border bg-white px-3 font-bold text-ink">
                          📷 {isEn ? "Doorstep Photo" : "صورة عند الباب"}
                          <input
                            type="file"
                            accept="image/jpeg,image/png,image/webp"
                            className="hidden"
                            onChange={(e) => {
                              const file = e.target.files?.[0];
                              if (file) void handlePhotoPod(a, "photo_doorstep", file);
                            }}
                          />
                        </label>
                        <button
                          type="button"
                          onClick={() => setFailModal(a)}
                          className="min-h-9 rounded-xl border border-danger/35 bg-white px-4 font-bold text-danger"
                        >
                          {isEn ? "Failed" : "تعذّر التسليم"}
                        </button>
                      </div>
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </>
      )}

      {/* Failure Modal */}
      {failModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-sm space-y-3 rounded-3xl bg-white p-5 shadow-2xl">
            <h3 className="text-base font-extrabold text-ink">
              {isEn ? `Delivery Failed — ${failModal.order_number}` : `تعذّر تسليم ${failModal.order_number}`}
            </h3>
            <select
              value={failReason}
              onChange={(e) => setFailReason(e.target.value as DeliveryFailureReason)}
              className="min-h-10 w-full rounded-xl border bg-white px-3 text-xs"
            >
              {FAIL_REASONS.map((r) => (
                <option key={r.value} value={r.value}>
                  {isEn ? r.en : r.ar}
                </option>
              ))}
            </select>
            <input
              value={failNotes}
              onChange={(e) => setFailNotes(e.target.value)}
              placeholder={isEn ? "Additional notes..." : "ملاحظات إضافية..."}
              className="min-h-10 w-full rounded-xl border px-3 text-xs"
            />
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy === `fail-${failModal.id}`}
                onClick={() => void handleFailSubmit()}
                className="min-h-10 flex-1 rounded-xl bg-danger text-xs font-extrabold text-white"
              >
                {isEn ? "Confirm Failure" : "تأكيد التعذّر"}
              </button>
              <button
                type="button"
                onClick={() => setFailModal(null)}
                className="min-h-10 rounded-xl border px-4 text-xs font-bold"
              >
                {isEn ? "Cancel" : "إلغاء"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
