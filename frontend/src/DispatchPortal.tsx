import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  ApiError,
  type CodCustodyEntry,
  type DispatchBoard,
  type DispatchBoardOrder,
  type PublicStore,
  type StaffMembership,
} from "./lib/api";
import { downloadExcelCsv } from "./lib/csvExport";
import type { Lang } from "./lib/i18n";
import { LiveTrackingMap, type MapMarkerPoint } from "./components/LiveTrackingMap";
import { LockIcon, ShieldCheckIcon, StoreIcon } from "./components/Icons";

interface Props {
  lang: Lang;
  token: string | null;
  stores: PublicStore[];
  storesState: "loading" | "ready" | "error";
  backendState: "warming" | "ready" | "down";
  memberships: StaffMembership[];
  onRetryConnection: () => void;
  onToggleLang: () => void;
  onNavigate: (path: "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin") => void;
  onOpenAccount: () => void;
}

const SLA_STYLE: Record<string, string> = {
  breached: "bg-danger text-white",
  warning: "bg-brand text-white",
  on_track: "bg-safe-soft text-safe",
  completed: "bg-canvas text-muted",
};

const COD_STATUS_AR: Record<string, string> = {
  pending_collection: "بانتظار التحصيل",
  collected_by_driver: "بحوزة المندوب",
  settled: "تمت التسوية",
  shortage_open: "يوجد عجز",
};

export function DispatchPortal({
  lang,
  token,
  stores,
  storesState,
  backendState,
  memberships,
  onRetryConnection,
  onToggleLang,
  onNavigate,
  onOpenAccount,
}: Props) {
  const isEn = lang === "en";
  const allowed = memberships.filter(
    (m) =>
      m.is_active &&
      (m.role_template === "store_admin" ||
        m.role_template === "dispatch_manager" ||
        m.effective_permissions.can_settle_cash),
  );
  const [selectedStoreId, setSelectedStoreId] = useState<string>(
    allowed[0]?.store_id ?? stores[0]?.id ?? "",
  );
  const activeMembership = allowed.find((m) => m.store_id === selectedStoreId) ?? null;

  const [tab, setTab] = useState<"kanban" | "map" | "cod">("kanban");
  const [board, setBoard] = useState<DispatchBoard | null>(null);
  const [codList, setCodList] = useState<CodCustodyEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);
  const [selectedDrivers, setSelectedDrivers] = useState<Record<string, string>>({});
  const [settleDrafts, setSettleDrafts] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!selectedStoreId && (allowed[0]?.store_id || stores[0]?.id)) {
      setSelectedStoreId(allowed[0]?.store_id ?? stores[0]?.id ?? "");
    }
  }, [allowed, selectedStoreId, stores]);

  const loadData = useCallback(async () => {
    if (!token || !selectedStoreId || !activeMembership) return;
    setLoading(true);
    try {
      const [bRes, cRes] = await Promise.all([
        api.dispatchBoard(selectedStoreId, token),
        api.dispatchCodCustody(selectedStoreId, token),
      ]);
      setBoard(bRes);
      setCodList(cRes);
    } catch (err) {
      setNotice({
        tone: "danger",
        text: err instanceof ApiError ? err.message : isEn ? "Failed to load dispatch data" : "تعذر تحميل بيانات التوزيع",
      });
    } finally {
      setLoading(false);
    }
  }, [activeMembership, isEn, selectedStoreId, token]);

  useEffect(() => {
    void loadData();
    if (!token || !selectedStoreId || !activeMembership) return;
    const id = window.setInterval(() => void loadData(), 30_000);
    return () => window.clearInterval(id);
  }, [activeMembership, loadData, selectedStoreId, token]);

  const handleAssign = async (order: DispatchBoardOrder) => {
    if (!token || !selectedStoreId) return;
    const driverId = selectedDrivers[order.id] || board?.drivers[0]?.user_id;
    if (!driverId) {
      setNotice({ tone: "warn", text: isEn ? "No active drivers available." : "لا يوجد مناديب نشطون للتعيين." });
      return;
    }
    setBusy(`assign-${order.id}`);
    setNotice(null);
    try {
      const res = await api.assignDriver(
        selectedStoreId,
        order.id,
        { driver_id: driverId, dispatch_now: true },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? `Order ${order.order_number} assigned to ${res.driver_name} and dispatched!`
          : `تم تعيين ${order.order_number} للمندوب ${res.driver_name} وإرساله للتوصيل!`,
      });
      await loadData();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleSettle = async (entry: CodCustodyEntry) => {
    if (!token || !selectedStoreId) return;
    const amt = (settleDrafts[entry.id] ?? entry.collected_cod_egp ?? entry.expected_cod_egp).trim();
    setBusy(`cod-${entry.id}`);
    setNotice(null);
    try {
      await api.settleCodCustody(
        selectedStoreId,
        entry.id,
        { settled_egp: amt, notes: isEn ? "Settled at dispatch tower" : "تمت التسوية في برج التوزيع" },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn ? `Settled ${amt} EGP for ${entry.order_number}` : `تمت تسوية ${amt} ج.م للطلب ${entry.order_number}`,
      });
      await loadData();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handlePurgePings = async () => {
    if (!token || !selectedStoreId) return;
    setBusy("purge");
    try {
      const res = await api.purgeLocationPings(selectedStoreId, token);
      setNotice({
        tone: "ok",
        text: isEn ? `Purged ${res.deleted} expired GPS pings.` : `تم حذف ${res.deleted} نقطة GPS منتهية الصلاحية.`,
      });
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const fleetMarkers = useMemo<MapMarkerPoint[]>(() => {
    if (!board) return [];
    const pts: MapMarkerPoint[] = [
      {
        id: "store",
        lat: Number(board.store_lat),
        lng: Number(board.store_lng),
        label: board.store_name_ar,
        kind: "store",
      },
    ];
    for (const o of board.orders) {
      if (o.status === "out_for_delivery" && o.last_driver_lat && o.last_driver_lng) {
        pts.push({
          id: `drv-${o.id}`,
          lat: Number(o.last_driver_lat),
          lng: Number(o.last_driver_lng),
          label: `${o.driver_name || "Driver"} · ${o.order_number}`,
          kind: "driver",
        });
      }
      if (o.status === "out_for_delivery" && o.customer_lat && o.customer_lng) {
        pts.push({
          id: `cust-${o.id}`,
          lat: Number(o.customer_lat),
          lng: Number(o.customer_lng),
          label: `${o.order_number} · ${o.district || ""}`,
          kind: "customer",
        });
      }
    }
    return pts;
  }, [board]);

  const packedOrders = (board?.orders ?? []).filter((o) => o.status === "packed");
  const enRouteOrders = (board?.orders ?? []).filter((o) => o.status === "out_for_delivery");
  const failedOrders = (board?.orders ?? []).filter((o) => o.status === "delivery_failed");
  const deliveredOrders = (board?.orders ?? []).filter((o) => o.status === "delivered");
  const atDoorCount = enRouteOrders.filter((o) => o.assignment_status === "arrived_at_door").length;

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-6xl flex-col space-y-5 px-4 pt-4 pb-16 sm:px-6 sm:pt-6 md:px-8">
      <header className="relative overflow-hidden rounded-3xl bg-gradient-to-l from-[#182230] via-[#1e3a5f] to-[#F96302] p-5 text-white shadow-md sm:p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-white/15 backdrop-blur-xs">
              <span className="text-2xl" aria-hidden="true">🗼</span>
            </div>
            <div>
              <h1 className="text-xl font-extrabold sm:text-2xl">
                {isEn ? "Dispatch Control Tower" : "برج التوزيع والمتابعة (/dispatch)"}
              </h1>
              <p className="text-xs font-medium text-white/85 sm:text-sm">
                {isEn
                  ? "Kanban, SLA timers, Leaflet fleet map & COD cash custody"
                  : "لوحة التوزيع، مؤقتات SLA، خريطة الأسطول الحية، وتسوية عهدة الكاش"}
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(
              [
                { p: "/", ar: "العميل", en: "Store" },
                { p: "/picker", ar: "التحضير", en: "Picker" },
                { p: "/driver", ar: "المندوب", en: "Driver" },
                { p: "/pos", ar: "الكاشير", en: "POS" },
                { p: "/admin", ar: "الإدارة", en: "Admin" },
              ] as const
            ).map((btn) => (
              <button
                key={btn.p}
                type="button"
                onClick={() => onNavigate(btn.p)}
                className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3 text-xs font-bold text-white hover:bg-white/20"
              >
                {isEn ? btn.en : btn.ar}
              </button>
            ))}
            <button
              type="button"
              onClick={onToggleLang}
              className="min-h-10 rounded-xl border border-white/30 bg-white/15 px-3 text-xs font-extrabold text-white"
            >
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
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <LockIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Sign in to access Dispatch" : "سجّل الدخول لفتح برج التوزيع"}
          </h2>
          <button
            type="button"
            onClick={onOpenAccount}
            className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white"
          >
            {isEn ? "Sign In" : "تسجيل الدخول"}
          </button>
        </section>
      ) : !activeMembership && (storesState === "error" || backendState === "down") ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <StoreIcon className="mx-auto h-10 w-10 text-danger" />
          <button type="button" onClick={onRetryConnection} className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white">
            {isEn ? "Retry" : "إعادة المحاولة"}
          </button>
        </section>
      ) : !activeMembership && storesState === "loading" ? (
        <section className="fw-card mx-auto w-full max-w-xl p-8 text-center text-sm text-muted">…</section>
      ) : !activeMembership ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <ShieldCheckIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-lg font-extrabold text-ink">
            {isEn ? "Dispatch manager or admin role required" : "يتطلب صلاحية مدير توزيع أو مدير متجر"}
          </h2>
        </section>
      ) : (
        <>
          {/* KPIs */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              { label: isEn ? "Packed Waiting" : "جاهز للتوزيع", val: String(packedOrders.length), cls: "text-brand" },
              { label: isEn ? "Out for Delivery" : "في الطريق", val: String(enRouteOrders.length), cls: "text-ink" },
              { label: isEn ? "At Door (OTP)" : "عند الباب (OTP)", val: String(atDoorCount), cls: "text-safe" },
              { label: isEn ? "Failed" : "تعذّر التسليم", val: String(failedOrders.length), cls: "text-danger" },
              { label: isEn ? "SLA Breaches" : "تجاوز SLA", val: String(board?.sla_breach_count ?? 0), cls: (board?.sla_breach_count ?? 0) > 0 ? "text-danger" : "text-safe" },
              { label: isEn ? "Open COD (EGP)" : "كاش مفتوح (ج.م)", val: board?.open_cod_total_egp ?? "0.00", cls: "text-brand" },
            ].map((k) => (
              <div key={k.label} className="fw-card p-4">
                <span className="block text-[11px] font-bold text-muted">{k.label}</span>
                <strong className={`mt-1 block text-xl font-extrabold ${k.cls}`}>{k.val}</strong>
              </div>
            ))}
          </div>

          {/* Sub-tabs */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex gap-1.5 rounded-2xl border bg-white p-1.5">
              {(
                [
                  { k: "kanban", ar: "لوحة التوزيع (Kanban)", en: "Kanban & SLA" },
                  { k: "map", ar: "خريطة الأسطول الحية", en: "Fleet Map" },
                  { k: "cod", ar: `عهدة الكاش (${codList.length})`, en: `COD Custody (${codList.length})` },
                ] as const
              ).map((item) => (
                <button
                  key={item.k}
                  type="button"
                  onClick={() => setTab(item.k)}
                  className={`min-h-10 rounded-xl px-4 text-xs font-extrabold ${
                    tab === item.k ? "bg-brand text-white" : "text-muted hover:text-ink"
                  }`}
                >
                  {isEn ? item.en : item.ar}
                </button>
              ))}
            </div>
            <button
              type="button"
              disabled={loading}
              onClick={() => void loadData()}
              className="min-h-10 rounded-xl bg-ink px-4 text-xs font-bold text-white"
            >
              {isEn ? "Refresh" : "تحديث"}
            </button>
          </div>

          {/* TAB 1: KANBAN */}
          {tab === "kanban" && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-4">
              {(
                [
                  { title: isEn ? `Ready / Packed (${packedOrders.length})` : `جاهز للتوزيع (${packedOrders.length})`, list: packedOrders, canAssign: true },
                  { title: isEn ? `On The Way (${enRouteOrders.length})` : `مع المندوب (${enRouteOrders.length})`, list: enRouteOrders, canAssign: false },
                  { title: isEn ? `Failed (${failedOrders.length})` : `تعذّر التسليم (${failedOrders.length})`, list: failedOrders, canAssign: true },
                  { title: isEn ? `Delivered (${deliveredOrders.length})` : `تم التسليم (${deliveredOrders.length})`, list: deliveredOrders.slice(0, 12), canAssign: false },
                ] as const
              ).map((col) => (
                <section key={col.title} className="fw-card flex flex-col space-y-3 p-4">
                  <h3 className="border-b pb-2 text-xs font-extrabold text-ink">{col.title}</h3>
                  {col.list.length === 0 ? (
                    <p className="py-4 text-center text-xs text-muted">{isEn ? "Empty" : "لا توجد طلبات"}</p>
                  ) : (
                    col.list.map((o) => (
                      <article key={o.id} className="space-y-2 rounded-2xl border bg-canvas/50 p-3 text-xs">
                        <div className="flex items-center justify-between gap-1">
                          <span className="font-mono font-extrabold text-ink">{o.order_number}</span>
                          <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${SLA_STYLE[o.sla.sla_state] || ""}`}>
                            {o.sla.sla_state === "breached"
                              ? isEn ? "SLA Breach" : "تأخير!"
                              : o.sla.adt_minutes !== null
                                ? `${o.sla.adt_minutes}m`
                                : o.sla.apt_minutes !== null
                                  ? `APT ${o.sla.apt_minutes}m`
                                  : "OK"}
                          </span>
                        </div>
                        <p className="text-[11px] text-muted">
                          {o.district || "—"} · {o.payable_total_egp} {isEn ? "EGP" : "ج.م"} ({o.payment_method.toUpperCase()})
                        </p>
                        {o.driver_name && (
                          <p className="text-[11px] font-bold text-ink">🛵 {o.driver_name}</p>
                        )}
                        {o.assignment_status === "arrived_at_door" && (
                          <span className="inline-block rounded-full bg-safe-soft px-2 py-0.5 text-[10px] font-bold text-safe">
                            {isEn ? "At Door — OTP Issued" : "وصل للباب — بانتظار OTP"}
                          </span>
                        )}
                        {o.delivery_failure_reason && (
                          <p className="rounded-lg bg-danger-soft px-2 py-1 text-[10px] font-bold text-danger">
                            {o.delivery_failure_reason}
                          </p>
                        )}
                        {col.canAssign && (
                          <div className="space-y-1.5 pt-1">
                            <select
                              value={selectedDrivers[o.id] ?? board?.drivers[0]?.user_id ?? ""}
                              onChange={(e) =>
                                setSelectedDrivers((p) => ({ ...p, [o.id]: e.target.value }))
                              }
                              className="min-h-9 w-full rounded-lg border bg-white px-2 text-xs"
                            >
                              {(board?.drivers ?? []).map((d) => (
                                <option key={d.user_id} value={d.user_id}>
                                  {d.full_name || d.user_id.slice(0, 6)} ({d.active_assignments_count})
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              disabled={busy === `assign-${o.id}`}
                              onClick={() => void handleAssign(o)}
                              className="min-h-9 w-full rounded-lg bg-brand text-xs font-extrabold text-white hover:bg-brand-hover disabled:opacity-50"
                            >
                              {busy === `assign-${o.id}`
                                ? "…"
                                : isEn ? "Assign & Dispatch" : "تعيين وإرسال للمندوب"}
                            </button>
                          </div>
                        )}
                      </article>
                    ))
                  )}
                </section>
              ))}
            </div>
          )}

          {/* TAB 2: FLEET MAP */}
          {tab === "map" && (
            <section className="fw-card space-y-3 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-extrabold text-ink">
                    {isEn ? "Active Fleet Map (OpenStreetMap)" : "خريطة الأسطول الحية (OpenStreetMap)"}
                  </h3>
                  <p className="text-xs text-muted">
                    {isEn
                      ? "Shows live GPS pins ONLY while orders are en route (privacy protected)."
                      : "تعرض مواقع المناديب فقط أثناء الرحلة وتُحجب فور الوصول للباب أو انتهاء الطلب."}
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy === "purge"}
                  onClick={() => void handlePurgePings()}
                  className="min-h-9 rounded-xl border bg-white px-3.5 text-xs font-bold text-ink hover:bg-canvas"
                >
                  {isEn ? "Purge Expired GPS" : "تنظيف نقاط GPS المنتهية"}
                </button>
              </div>
              <LiveTrackingMap markers={fleetMarkers} heightClass="h-96" />
            </section>
          )}

          {/* TAB 3: COD CASH CUSTODY */}
          {tab === "cod" && (
            <section className="fw-card space-y-3 p-5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn ? "Driver COD Cash Custody Ledger" : "دفتر عهدة الكاش للمناديب (COD Custody)"}
                </h3>
                <button
                  type="button"
                  onClick={() =>
                    downloadExcelCsv(
                      "foodwise-cod-custody.csv",
                      ["Order", "Driver", "Expected EGP", "Collected EGP", "Settled EGP", "Shortage EGP", "Status"],
                      codList.map((c) => [c.order_number, c.driver_name, c.expected_cod_egp, c.collected_cod_egp, c.settled_egp, c.shortage_egp, c.status]),
                    )
                  }
                  className="min-h-9 rounded-xl border bg-white px-3 font-bold"
                >
                  {isEn ? "Export CSV" : "تحميل CSV"}
                </button>
              </div>
              {codList.length === 0 ? (
                <p className="text-muted">{isEn ? "No COD custody records yet." : "لا توجد عُهد كاش مسجلة بعد."}</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b text-muted">
                        <th className="py-2 text-start">{isEn ? "Order" : "الطلب"}</th>
                        <th className="py-2 text-start">{isEn ? "Driver" : "المندوب"}</th>
                        <th className="py-2 text-start">{isEn ? "Expected" : "المتوقع"}</th>
                        <th className="py-2 text-start">{isEn ? "Collected" : "المحصّل"}</th>
                        <th className="py-2 text-start">{isEn ? "Settled" : "المُسلّم"}</th>
                        <th className="py-2 text-start">{isEn ? "Shortage" : "العجز"}</th>
                        <th className="py-2 text-start">{isEn ? "Action" : "الحالة / التسوية"}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {codList.map((c) => (
                        <tr key={c.id}>
                          <td className="py-2.5 font-mono font-bold">{c.order_number}</td>
                          <td className="py-2.5">{c.driver_name || "—"}</td>
                          <td className="py-2.5 font-bold">{c.expected_cod_egp}</td>
                          <td className="py-2.5">{c.collected_cod_egp}</td>
                          <td className="py-2.5">{c.settled_egp}</td>
                          <td className={`py-2.5 font-bold ${Number(c.shortage_egp) > 0 ? "text-danger" : "text-safe"}`}>
                            {c.shortage_egp}
                          </td>
                          <td className="py-2.5">
                            {c.status === "settled" ? (
                              <span className="rounded-full bg-safe-soft px-2.5 py-0.5 font-bold text-safe">
                                {isEn ? "Settled" : "تمت التسوية"}
                              </span>
                            ) : (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="rounded-full bg-brand-soft px-2 py-0.5 font-bold text-brand">
                                  {isEn ? c.status : COD_STATUS_AR[c.status] || c.status}
                                </span>
                                <input
                                  className="min-h-8 w-20 rounded-lg border bg-white px-2 text-xs"
                                  value={settleDrafts[c.id] ?? (Number(c.collected_cod_egp) > 0 ? c.collected_cod_egp : c.expected_cod_egp)}
                                  onChange={(e) => setSettleDrafts((p) => ({ ...p, [c.id]: e.target.value }))}
                                />
                                <button
                                  type="button"
                                  disabled={busy === `cod-${c.id}`}
                                  onClick={() => void handleSettle(c)}
                                  className="min-h-8 rounded-lg bg-safe px-3 font-bold text-white"
                                >
                                  {isEn ? "Settle" : "تسوية الكاش"}
                                </button>
                              </div>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
