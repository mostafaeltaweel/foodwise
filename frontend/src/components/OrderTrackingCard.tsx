import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { RealtimeChannel } from "@supabase/supabase-js";
import {
  api,
  ApiError,
  type CustomerOtpRefresh,
  type CustomerTracking,
  type OrderOut,
} from "../lib/api";
import type { Lang } from "../lib/i18n";
import { supabase } from "../lib/supabase";
import { LiveTrackingMap, type MapMarkerPoint } from "./LiveTrackingMap";

interface Props {
  lang: Lang;
  token: string;
  householdId: string;
  order: OrderOut;
}

export function OrderTrackingCard({ lang, token, householdId, order }: Props) {
  const isEn = lang === "en";
  const [open, setOpen] = useState(true);
  const [tracking, setTracking] = useState<CustomerTracking | null>(null);
  const [otp, setOtp] = useState<CustomerOtpRefresh | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [liveDriverPos, setLiveDriverPos] = useState<{ lat: number; lng: number } | null>(null);
  const channelRef = useRef<RealtimeChannel | null>(null);

  const loadTracking = useCallback(async () => {
    try {
      const res = await api.customerOrderTracking(householdId, order.id, token);
      setTracking(res);
      setErr(null);
      if (res.live_tracking_active && res.driver_lat && res.driver_lng) {
        setLiveDriverPos({ lat: Number(res.driver_lat), lng: Number(res.driver_lng) });
      } else {
        setLiveDriverPos(null);
      }
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : isEn ? "Could not load tracking" : "تعذّر تحميل بيانات التتبع");
    }
  }, [householdId, order.id, token, isEn]);

  useEffect(() => {
    if (!open) return;
    void loadTracking();
    const id = window.setInterval(() => void loadTracking(), 20_000);
    return () => window.clearInterval(id);
  }, [loadTracking, open]);

  // Subscribe to Private Realtime Broadcast ONLY while en_route
  useEffect(() => {
    if (!supabase || !tracking?.live_tracking_active || !tracking.realtime_channel) {
      if (channelRef.current && supabase) {
        void supabase.removeChannel(channelRef.current);
        channelRef.current = null;
      }
      return;
    }
    const ch = supabase.channel(tracking.realtime_channel, { config: { private: true } });
    ch.on("broadcast", { event: "driver_location" }, (msg) => {
      const p = msg.payload as { lat?: number; lng?: number } | undefined;
      if (p && typeof p.lat === "number" && typeof p.lng === "number") {
        setLiveDriverPos({ lat: p.lat, lng: p.lng });
      }
    });
    ch.subscribe();
    channelRef.current = ch;
    return () => {
      if (supabase) void supabase.removeChannel(ch);
      channelRef.current = null;
    };
  }, [tracking?.live_tracking_active, tracking?.realtime_channel]);

  const handleRefreshOtp = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.refreshCustomerOtp(householdId, order.id, token);
      setOtp(res);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : isEn ? "Could not generate OTP" : "تعذر تحديث كود التسليم");
    } finally {
      setBusy(false);
    }
  };

  const markers = useMemo<MapMarkerPoint[]>(() => {
    if (!tracking || !tracking.live_tracking_active) return [];
    const pts: MapMarkerPoint[] = [];
    if (tracking.store_lat && tracking.store_lng) {
      pts.push({
        id: "store",
        lat: Number(tracking.store_lat),
        lng: Number(tracking.store_lng),
        label: isEn ? "Store" : "المتجر",
        kind: "store",
      });
    }
    if (tracking.customer_lat && tracking.customer_lng) {
      pts.push({
        id: "home",
        lat: Number(tracking.customer_lat),
        lng: Number(tracking.customer_lng),
        label: isEn ? "Your Home" : "عنوانك",
        kind: "customer",
      });
    }
    if (liveDriverPos) {
      pts.push({
        id: "driver",
        lat: liveDriverPos.lat,
        lng: liveDriverPos.lng,
        label: tracking.driver_name || (isEn ? "Driver" : "المندوب"),
        kind: "driver",
      });
    }
    return pts;
  }, [isEn, liveDriverPos, tracking]);

  const isAtDoor = tracking?.assignment_status === "arrived_at_door" || Boolean(order.arrived_at_door_at);

  return (
    <div className="space-y-2.5 rounded-2xl border border-brand/30 bg-white p-3.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-extrabold text-brand">
          {isAtDoor
            ? isEn ? "Driver arrived at your door!" : "المندوب وصل للباب!"
            : order.status === "delivery_failed"
              ? isEn ? "Delivery attempt failed" : "تعذّرت محاولة التوصيل"
              : isEn ? "Live Driver Tracking" : "تتبّع المندوب مباشر"}
        </span>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="font-bold text-muted hover:text-ink"
        >
          {open ? (isEn ? "Hide" : "إخفاء") : isEn ? "Show" : "عرض"}
        </button>
      </div>

      {open && (
        <>
          {tracking?.live_tracking_active && !isAtDoor && (
            <div className="space-y-2">
              {markers.length > 0 ? (
                <LiveTrackingMap markers={markers} heightClass="h-52" />
              ) : (
                <p className="rounded-xl bg-canvas p-3 text-center text-muted">
                  {isEn ? "Waiting for driver's GPS signal..." : "بانتظار إشارة موقع المندوب…"}
                </p>
              )}
              {tracking.driver_ping_at && (
                <p className="text-[10px] text-muted">
                  {isEn ? "Last GPS update:" : "آخر تحديث موقع:"}{" "}
                  {new Date(tracking.driver_ping_at).toLocaleTimeString()}
                </p>
              )}
            </div>
          )}

          {isAtDoor && (
            <div className="space-y-2.5 rounded-xl border border-safe/35 bg-safe-soft/45 p-3">
              <p className="font-bold text-safe">
                {isEn
                  ? "Live GPS stopped for your privacy. Share this 4-digit OTP with the driver upon delivery:"
                  : "تم إيقاف البث المباشر لحماية خصوصيتك. شارك كود التسليم المكون من 4 أرقام مع المندوب:"}
              </p>
              {otp ? (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-white px-4 py-2.5">
                  <span className="font-mono text-2xl font-extrabold tracking-[0.25em] text-ink" dir="ltr">
                    {otp.otp_code}
                  </span>
                  <span className="text-[11px] font-bold text-muted">
                    {isEn ? "Valid until" : "صالح حتى"}{" "}
                    {new Date(otp.expires_at).toLocaleTimeString()}
                  </span>
                </div>
              ) : null}
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleRefreshOtp()}
                className="min-h-10 w-full rounded-xl bg-safe px-4 text-xs font-extrabold text-white disabled:opacity-50"
              >
                {busy
                  ? "…"
                  : otp
                    ? isEn ? "Refresh OTP Code" : "توليد كود جديد (OTP)"
                    : isEn ? "Show / Refresh Delivery OTP" : "عرض / تحديث كود التسليم (OTP)"}
              </button>
              {err && <p className="text-xs font-bold text-danger">{err}</p>}
            </div>
          )}

          {order.status === "delivery_failed" && order.delivery_failure_reason && (
            <p className="rounded-xl bg-danger-soft px-3 py-2 font-bold text-danger">
              {order.delivery_failure_reason}
            </p>
          )}
        </>
      )}
    </div>
  );
}
