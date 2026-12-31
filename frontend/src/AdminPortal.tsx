import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type AdminProfitDashboard,
  type AuditLogEntry,
  type NearExpiryBatch,
  type PickerOrder,
  type PublicStore,
  type RefundAdjustment,
  type RefundAdjustmentType,
  type SkuMarginHealth,
  type StaffMembership,
  type StaffPermissionKey,
  type StaffRoleTemplate,
  type StoreSettings,
  type WasteLog,
  type WhatIfSimulation,
} from "./lib/api";
import { pickLocalized, type Lang } from "./lib/i18n";
import {
  CheckCircleIcon,
  LockIcon,
  ShieldCheckIcon,
  StoreIcon,
  UsersIcon,
} from "./components/Icons";

interface AdminPortalProps {
  lang: Lang;
  token: string | null;
  stores: PublicStore[];
  storesState: "loading" | "ready" | "error";
  backendState: "warming" | "ready" | "down";
  memberships: StaffMembership[];
  hasActiveAdmin: boolean | null;
  onRetryConnection: () => void;
  onBootstrapCompleted: (membership: StaffMembership) => void;
  onToggleLang: () => void;
  onNavigate: (path: "/" | "/picker" | "/admin") => void;
  onOpenAccount: () => void;
}

type AdminTab = "pnl" | "margins" | "recovery" | "staff" | "audit";

const ROLE_OPTIONS: Array<{ value: StaffRoleTemplate; ar: string; en: string }> = [
  { value: "store_admin", ar: "مدير متجر (كامل)", en: "Store Admin" },
  { value: "catalog_pricing_manager", ar: "مدير تسعير وكتالوج", en: "Catalog & Pricing Manager" },
  { value: "dispatch_manager", ar: "مدير تشغيل وتوصيل", en: "Dispatch Manager" },
  { value: "picker_packer", ar: "محضّر طلبات (Picker)", en: "Picker / Packer" },
  { value: "delivery_driver", ar: "مندوب توصيل", en: "Delivery Driver" },
];

const PERM_KEYS: Array<{ key: StaffPermissionKey; ar: string; en: string }> = [
  { key: "can_view_costs", ar: "عرض التكلفة والأرباح", en: "View costs & P&L" },
  { key: "can_edit_prices", ar: "تعديل الأسعار والعروض", en: "Edit prices & offers" },
  { key: "can_manage_staff", ar: "إدارة الموظفين والتدقيق", en: "Manage staff & audit" },
  { key: "can_cancel_orders", ar: "إلغاء الطلبات والمطابقة", en: "Cancel orders & reconcile" },
  { key: "can_settle_cash", ar: "تسوية عهدة الكاش", en: "Settle COD cash" },
];

const REFUND_TYPES: Array<{ value: RefundAdjustmentType; ar: string; en: string }> = [
  { value: "partial_refund", ar: "استرداد جزئي", en: "Partial refund" },
  { value: "full_cancel", ar: "إلغاء كامل", en: "Full cancel" },
  { value: "return_to_waste", ar: "مرتجع طازج (إلى الهالك)", en: "Return to waste (perishable)" },
  { value: "return_to_stock", ar: "مرتجع جاف سليم (للمخزون)", en: "Return to stock (sealed dry)" },
  { value: "price_adjustment", ar: "تسوية سعر", en: "Price adjustment" },
];

export function AdminPortal({
  lang,
  token,
  stores,
  storesState,
  backendState,
  memberships,
  hasActiveAdmin,
  onRetryConnection,
  onBootstrapCompleted,
  onToggleLang,
  onNavigate,
  onOpenAccount,
}: AdminPortalProps) {
  const isEn = lang === "en";
  const [selectedStoreId, setSelectedStoreId] = useState<string>(
    memberships[0]?.store_id ?? stores[0]?.id ?? "",
  );
  const activeMembership =
    memberships.find((m) => m.is_active && m.store_id === selectedStoreId) ?? null;
  const perms = activeMembership?.effective_permissions ?? null;

  const [tab, setTab] = useState<AdminTab>("pnl");
  const [days, setDays] = useState<number>(30);
  const [horizonDays, setHorizonDays] = useState<number>(14);
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  // Data slices
  const [pnl, setPnl] = useState<AdminProfitDashboard | null>(null);
  const [settings, setSettings] = useState<StoreSettings | null>(null);
  const [settingsDraft, setSettingsDraft] = useState({
    min_margin_pct: "10.00",
    customer_delivery_fee_egp: "25.00",
    monthly_fixed_overhead_egp: "0.00",
    sla_pick_minutes: 15,
    reservation_ttl_minutes: 15,
    near_expiry_days: 7,
  });
  const [whatIfInput, setWhatIfInput] = useState({
    price_change_pct: "0",
    cost_change_pct: "0",
    markdown_recovery_pct: "30",
  });
  const [whatIfResult, setWhatIfResult] = useState<WhatIfSimulation | null>(null);

  const [margins, setMargins] = useState<SkuMarginHealth[]>([]);
  const [offerEdits, setOfferEdits] = useState<
    Record<string, { price_egp: string; cost_price_egp: string; markdown_pct: string }>
  >({});
  const [batchDraft, setBatchDraft] = useState({
    store_offer_id: "",
    lot_code: "",
    qty: "10",
    expires_at: "2027-06-30",
    unit_cost_egp: "",
  });

  const [nearExpiry, setNearExpiry] = useState<NearExpiryBatch[]>([]);
  const [wasteLogs, setWasteLogs] = useState<WasteLog[]>([]);
  const [refunds, setRefunds] = useState<RefundAdjustment[]>([]);
  const [storeOrders, setStoreOrders] = useState<PickerOrder[]>([]);
  const [refundDraft, setRefundDraft] = useState({
    order_id: "",
    order_item_id: "",
    adjustment_type: "return_to_waste" as RefundAdjustmentType,
    qty: "1",
    sales_adjustment_egp: "0.00",
    is_perishable: true,
    inspection_passed: false,
    reason: "",
  });

  const [staffList, setStaffList] = useState<StaffMembership[]>([]);
  const [newStaffEmail, setNewStaffEmail] = useState("");
  const [newStaffRole, setNewStaffRole] = useState<StaffRoleTemplate>("picker_packer");
  const [newStaffOverrides, setNewStaffOverrides] = useState<
    Partial<Record<StaffPermissionKey, boolean>>
  >({});

  const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([]);

  useEffect(() => {
    if (!selectedStoreId && (memberships[0]?.store_id || stores[0]?.id)) {
      setSelectedStoreId(memberships[0]?.store_id ?? stores[0]?.id ?? "");
    }
  }, [memberships, selectedStoreId, stores]);

  const loadTab = useCallback(async () => {
    if (!token || !selectedStoreId || !activeMembership || !perms) return;
    setNotice(null);
    try {
      if (tab === "pnl") {
        const [pnlRes, settingsRes] = await Promise.all([
          perms.can_view_costs ? api.adminPnl(selectedStoreId, days, token) : Promise.resolve(null),
          api.adminSettings(selectedStoreId, token).catch(() => null),
        ]);
        if (pnlRes) setPnl(pnlRes);
        if (settingsRes) {
          setSettings(settingsRes);
          setSettingsDraft({
            min_margin_pct: settingsRes.min_margin_pct,
            customer_delivery_fee_egp: settingsRes.customer_delivery_fee_egp,
            monthly_fixed_overhead_egp: settingsRes.monthly_fixed_overhead_egp,
            sla_pick_minutes: settingsRes.sla_pick_minutes,
            reservation_ttl_minutes: settingsRes.reservation_ttl_minutes,
            near_expiry_days: settingsRes.near_expiry_days,
          });
        }
      } else if (tab === "margins" && perms.can_view_costs) {
        const rows = await api.adminMargins(selectedStoreId, token);
        setMargins(rows);
        setOfferEdits(
          Object.fromEntries(
            rows.map((r) => [
              r.store_offer_id,
              {
                price_egp: r.price_egp,
                cost_price_egp: r.cost_price_egp,
                markdown_pct: r.markdown_pct,
              },
            ]),
          ),
        );
        if (rows[0] && !batchDraft.store_offer_id) {
          setBatchDraft((prev) => ({
            ...prev,
            store_offer_id: rows[0].store_offer_id,
            unit_cost_egp: rows[0].cost_price_egp,
          }));
        }
      } else if (tab === "recovery" && perms.can_view_costs) {
        const [neRes, wRes, refRes, ordRes] = await Promise.all([
          api.adminNearExpiry(selectedStoreId, horizonDays, token),
          api.storeWasteLogs(selectedStoreId, token),
          api.adminRefunds(selectedStoreId, token),
          api.pickerOrders(selectedStoreId, token).catch(() => [] as PickerOrder[]),
        ]);
        setNearExpiry(neRes);
        setWasteLogs(wRes);
        setRefunds(refRes);
        setStoreOrders(ordRes);
      } else if (tab === "staff" && perms.can_manage_staff) {
        setStaffList(await api.adminStaff(selectedStoreId, token));
      } else if (tab === "audit" && perms.can_manage_staff) {
        setAuditLogs(await api.adminAuditLogs(selectedStoreId, token));
      }
    } catch (err) {
      setNotice({
        tone: "danger",
        text: err instanceof ApiError ? err.message : isEn ? "Failed to load data" : "تعذر تحميل البيانات",
      });
    }
  }, [activeMembership, batchDraft.store_offer_id, days, horizonDays, isEn, perms, selectedStoreId, tab, token]);

  useEffect(() => {
    void loadTab();
  }, [loadTab]);

  const handleBootstrapFounder = async () => {
    if (!token || !selectedStoreId) return;
    setBusy("bootstrap");
    setNotice(null);
    try {
      const m = await api.bootstrapFounder(selectedStoreId, token);
      setNotice({
        tone: "ok",
        text: isEn
          ? "Founding store administrator activated!"
          : "تم تعيين حسابك كمدير المتجر المؤسس بنجاح!",
      });
      onBootstrapCompleted(m);
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleRunWhatIf = async () => {
    if (!token || !selectedStoreId) return;
    setBusy("whatif");
    try {
      const res = await api.adminWhatIf(
        selectedStoreId,
        {
          days,
          price_change_pct: whatIfInput.price_change_pct,
          cost_change_pct: whatIfInput.cost_change_pct,
          markdown_recovery_pct: whatIfInput.markdown_recovery_pct,
        },
        token,
      );
      setWhatIfResult(res);
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleSaveSettings = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !selectedStoreId) return;
    setBusy("settings");
    try {
      const updated = await api.updateAdminSettings(selectedStoreId, settingsDraft, token);
      setSettings(updated);
      setNotice({ tone: "ok", text: isEn ? "Store settings updated." : "تم حفظ إعدادات المتجر." });
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleSaveOffer = async (offerId: string) => {
    if (!token || !selectedStoreId) return;
    const draft = offerEdits[offerId];
    if (!draft) return;
    setBusy(`offer-${offerId}`);
    try {
      await api.updateAdminOffer(selectedStoreId, offerId, draft, token);
      setNotice({ tone: "ok", text: isEn ? "Offer pricing saved." : "تم تحديث سعر وتكلفة العرض." });
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleQuickMarkdown = async (offerId: string, pct: string) => {
    if (!token || !selectedStoreId) return;
    setBusy(`md-${offerId}`);
    try {
      await api.updateAdminOffer(selectedStoreId, offerId, { markdown_pct: pct }, token);
      setNotice({
        tone: "ok",
        text: isEn ? `Applied -${pct}% markdown.` : `تم تطبيق خصم -${pct}% بنجاح.`,
      });
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleReceiveBatch = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !selectedStoreId || !batchDraft.store_offer_id) return;
    setBusy("receive-batch");
    try {
      await api.receiveAdminBatch(
        selectedStoreId,
        {
          store_offer_id: batchDraft.store_offer_id,
          lot_code: batchDraft.lot_code.trim() || null,
          qty: Number(batchDraft.qty),
          expires_at: batchDraft.expires_at,
          unit_cost_egp: batchDraft.unit_cost_egp,
        },
        token,
      );
      setNotice({ tone: "ok", text: isEn ? "New batch received." : "تم استلام الدفعة الجديدة وإضافتها للرصيد." });
      setBatchDraft((prev) => ({ ...prev, lot_code: "" }));
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleRecordRefund = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !selectedStoreId || !refundDraft.order_id) return;
    setBusy("refund");
    try {
      await api.recordAdminRefund(
        selectedStoreId,
        {
          order_id: refundDraft.order_id,
          order_item_id: refundDraft.order_item_id || null,
          adjustment_type: refundDraft.adjustment_type,
          qty: Number(refundDraft.qty),
          sales_adjustment_egp: refundDraft.sales_adjustment_egp,
          is_perishable: refundDraft.is_perishable,
          inspection_passed: refundDraft.inspection_passed,
          reason: refundDraft.reason.trim(),
        },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? "Immutable refund/adjustment entry appended."
          : "تم تسجيل القيد في دفتر التسويات غير القابل للتعديل.",
      });
      setRefundDraft((prev) => ({ ...prev, reason: "", sales_adjustment_egp: "0.00" }));
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleAddStaff = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !selectedStoreId || !newStaffEmail.trim()) return;
    setBusy("add-staff");
    try {
      await api.addAdminStaff(
        selectedStoreId,
        {
          email: newStaffEmail.trim(),
          role_template: newStaffRole,
          permissions_override: newStaffOverrides,
        },
        token,
      );
      setNotice({ tone: "ok", text: isEn ? "Staff member saved." : "تمت إضافة/تحديث الموظف بنجاح." });
      setNewStaffEmail("");
      setNewStaffOverrides({});
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleToggleStaffActive = async (m: StaffMembership) => {
    if (!token || !selectedStoreId) return;
    setBusy(`staff-${m.id}`);
    try {
      await api.updateAdminStaff(selectedStoreId, m.id, { is_active: !m.is_active }, token);
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const selectedRefundOrder = storeOrders.find((o) => o.id === refundDraft.order_id) ?? null;
  const maxDailySales = Math.max(
    1,
    ...(pnl?.daily_rows.map((d) => Math.max(0, Number(d.net_sales_egp))) ?? [1]),
  );

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-6xl flex-col space-y-5 px-4 pt-4 pb-16 sm:px-6 sm:pt-6 md:px-8">
      {/* Header */}
      <header className="relative overflow-hidden rounded-3xl bg-gradient-to-l from-[#182230] via-[#263449] to-[#F96302] p-5 text-white shadow-md sm:p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-white/15 backdrop-blur-xs">
              <ShieldCheckIcon className="h-6 w-6 text-white" />
            </div>
            <div>
              <h1 className="text-xl font-extrabold sm:text-2xl">
                {isEn ? "Store Admin & Commercial BI" : "لوحة الإدارة والأرباح (Admin BI)"}
              </h1>
              <p className="text-xs font-medium text-white/85 sm:text-sm">
                {isEn
                  ? "6-state P&L, SKU margins, near-expiry recovery, RBAC & audit trail"
                  : "أرباح صافية دون ازدواج حساب، هوامش الأصناف، تقليل الهالك، صلاحيات RBAC"}
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onNavigate("/")}
              className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
            >
              {isEn ? "Customer App" : "تطبيق العميل"}
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/picker")}
              className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
            >
              {isEn ? "Picker Queue" : "بوابة التحضير"}
            </button>
            <button
              type="button"
              onClick={onToggleLang}
              className="min-h-10 rounded-xl border border-white/30 bg-white/15 px-3.5 text-xs font-extrabold text-white hover:bg-white/25"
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

      {/* Auth Gate */}
      {!token ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <LockIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Sign in to access Store Admin" : "سجّل الدخول لفتح لوحة الإدارة"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "All staff provisioning, costs, and P&L views require authenticated RBAC access."
              : "إدارة الموظفين وتقارير الأرباح والتكاليف محمية بتسجيل الدخول وصلاحيات RBAC."}
          </p>
          <button
            type="button"
            onClick={onOpenAccount}
            className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover"
          >
            {isEn ? "Go to Sign In" : "تسجيل الدخول"}
          </button>
        </section>
      ) : !activeMembership && (storesState === "error" || backendState === "down") ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 border-danger/30 p-8 text-center">
          <StoreIcon className="mx-auto h-10 w-10 text-danger" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Cannot reach the backend server" : "تعذّر الاتصال بالخادم حاليًا"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "The API server did not respond. Verify the backend deployment or retry in a moment."
              : "لم يستجب خادم الـ API للتحقق من حالة المتجر أو صلاحيات الإدارة. تأكد من تشغيل الخادم ثم أعد المحاولة."}
          </p>
          <button
            type="button"
            onClick={onRetryConnection}
            className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover"
          >
            {isEn ? "Retry Connection" : "إعادة المحاولة"}
          </button>
        </section>
      ) : !activeMembership && (storesState === "loading" || hasActiveAdmin === null) ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <div className="mx-auto h-10 w-10 animate-spin rounded-full border-4 border-brand border-t-transparent" />
          <p className="text-sm font-bold text-muted">
            {isEn ? "Checking store status & permissions..." : "جاري التحقق من حالة المتجر والصلاحيات…"}
          </p>
        </section>
      ) : !activeMembership && hasActiveAdmin === false ? (
        /* One-time Founding Store Admin Bootstrap */
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 border-brand/30 p-8 text-center">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-soft text-brand">
            <StoreIcon className="h-7 w-7" />
          </div>
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Activate Founding Store Admin" : "تفعيل مدير المتجر المؤسس (مرة واحدة)"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "This store currently has zero active administrators. Claim founding Store Admin access once to manage staff, pricing, margins, and P&L."
              : "لا يوجد مدير نشط لهذا المتجر حاليًا. يمكنك تفعيل حسابك الآن كمدير مؤسس للتحكم في الأسعار والطلبات والموظفين والأرباح."}
          </p>
          <button
            type="button"
            disabled={busy === "bootstrap" || !selectedStoreId}
            onClick={() => void handleBootstrapFounder()}
            className="min-h-12 w-full rounded-xl bg-brand px-6 text-sm font-extrabold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
          >
            {busy === "bootstrap"
              ? "…"
              : isEn
                ? "Claim Founding Store Admin"
                : "تعيين حسابي كمدير المتجر المؤسس"}
          </button>
        </section>
      ) : !activeMembership || !perms ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <UsersIcon className="mx-auto h-10 w-10 text-muted" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Admin access required" : "صلاحية الإدارة مطلوبة"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "Your account does not have an active staff membership for this store."
              : "لا يملك حسابك عضوية موظف نشطة في هذا المتجر."}
          </p>
        </section>
      ) : (
        <>
          {/* Admin Tab Bar */}
          <nav className="flex items-center gap-2 overflow-x-auto rounded-2xl border bg-white p-1.5 whitespace-nowrap shadow-xs">
            {(
              [
                { key: "pnl", show: perms.can_view_costs || perms.can_manage_staff, ar: "الأرباح والتوقعات", en: "P&L & Forecast" },
                { key: "margins", show: perms.can_view_costs, ar: "الهوامش والكتالوج", en: "Margins & Catalog" },
                { key: "recovery", show: perms.can_view_costs, ar: "قرب الانتهاء والهالك والمرتجعات", en: "Expiry, Waste & Refunds" },
                { key: "staff", show: perms.can_manage_staff, ar: "الموظفين والصلاحيات", en: "Staff & RBAC" },
                { key: "audit", show: perms.can_manage_staff, ar: "سجل التدقيق", en: "Audit Log" },
              ] as const
            )
              .filter((item) => item.show)
              .map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => setTab(item.key)}
                  className={`min-h-10 rounded-xl px-4 text-xs font-extrabold sm:text-sm ${
                    tab === item.key
                      ? "bg-brand text-white shadow-xs"
                      : "text-muted hover:bg-brand-soft/60 hover:text-brand"
                  }`}
                >
                  {isEn ? item.en : item.ar}
                </button>
              ))}
          </nav>

          {/* TAB 1: P&L, Forecast, What-If & Settings */}
          {tab === "pnl" && (
            <div className="space-y-5">
              {perms.can_view_costs && pnl && (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-lg font-extrabold text-ink">
                      {isEn ? `Commercial P&L (${days} days)` : `ملخص الأرباح التجارية (${days} يوم)`}
                    </h2>
                    <div className="flex gap-1.5">
                      {[7, 30, 90].map((w) => (
                        <button
                          key={w}
                          type="button"
                          onClick={() => setDays(w)}
                          className={`rounded-full px-3.5 py-1 text-xs font-bold ${
                            days === w ? "bg-ink text-white" : "border bg-white text-muted"
                          }`}
                        >
                          {w}d
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                    {[
                      { label: isEn ? "Net Sales" : "صافي المبيعات", value: pnl.net_sales_egp, cls: "text-ink" },
                      { label: isEn ? "COGS" : "تكلفة البضاعة", value: pnl.cogs_egp, cls: "text-muted" },
                      { label: isEn ? "Gross Profit" : "مجمل الربح", value: pnl.gross_profit_egp, cls: "text-safe" },
                      { label: isEn ? "Shrinkage" : "الهالك", value: pnl.shrinkage_egp, cls: "text-danger" },
                      { label: isEn ? "Contribution" : "ربح المساهمة", value: pnl.contribution_profit_egp, cls: "text-brand" },
                      { label: isEn ? "Operating" : "الربح التشغيلي", value: pnl.operating_profit_egp, cls: "text-ink" },
                    ].map((kpi) => (
                      <div key={kpi.label} className="fw-card p-4">
                        <span className="block text-[11px] font-bold text-muted">{kpi.label}</span>
                        <strong className={`mt-1 block text-lg font-extrabold ${kpi.cls}`}>
                          {kpi.value}
                        </strong>
                        <span className="text-[10px] text-muted">{isEn ? "EGP" : "ج.م"}</span>
                      </div>
                    ))}
                  </div>

                  {/* Daily Net Sales Mini Bar Chart */}
                  <section className="fw-card space-y-3 p-5">
                    <h3 className="text-sm font-extrabold text-ink">
                      {isEn ? "Daily Net Sales Trend" : "منحنى صافي المبيعات اليومي"}
                    </h3>
                    <div className="flex h-28 items-end gap-1 overflow-x-auto pt-2">
                      {pnl.daily_rows.map((d) => {
                        const pct = Math.max(4, Math.round((Math.max(0, Number(d.net_sales_egp)) / maxDailySales) * 100));
                        return (
                          <div
                            key={d.day_date}
                            title={`${d.day_date}: ${d.net_sales_egp} EGP`}
                            className="flex min-w-[10px] flex-1 flex-col items-center gap-1"
                          >
                            <div
                              style={{ height: `${pct}%` }}
                              className="w-full rounded-t-md bg-brand/85 hover:bg-brand"
                            />
                          </div>
                        );
                      })}
                    </div>
                  </section>

                  {/* Deterministic Forecast + What-If Simulator */}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <section className="fw-card space-y-3 p-5">
                      <h3 className="text-sm font-extrabold text-ink">
                        {isEn ? "Rolling Run-Rate Forecast (Decimal)" : "توقعات المبيعات والربح (حساب دقيق)"}
                      </h3>
                      <table className="w-full text-xs">
                        <thead>
                          <tr className="border-b text-muted">
                            <th className="py-2 text-start">{isEn ? "Horizon" : "المدة"}</th>
                            <th className="py-2 text-start">Low (0.85x)</th>
                            <th className="py-2 text-start">Base (1.0x)</th>
                            <th className="py-2 text-start">High (1.15x)</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y font-bold">
                          {[pnl.forecast_7d, pnl.forecast_30d].map((fc) => (
                            <tr key={fc.horizon_days}>
                              <td className="py-2.5">{fc.horizon_days}d</td>
                              <td className="py-2.5 text-muted">{fc.low_net_sales_egp}</td>
                              <td className="py-2.5 text-brand">{fc.base_net_sales_egp}</td>
                              <td className="py-2.5 text-safe">{fc.high_net_sales_egp}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </section>

                    <section className="fw-card space-y-3 p-5">
                      <h3 className="text-sm font-extrabold text-ink">
                        {isEn ? "What-If Price / Cost Simulator" : "محاكي ماذا لو (السعر / التكلفة / الهالك)"}
                      </h3>
                      <div className="grid grid-cols-3 gap-2 text-xs">
                        <label className="space-y-1">
                          <span className="font-semibold text-muted">{isEn ? "Price %" : "السعر %"}</span>
                          <input
                            type="number"
                            value={whatIfInput.price_change_pct}
                            onChange={(e) => setWhatIfInput((p) => ({ ...p, price_change_pct: e.target.value }))}
                            className="min-h-9 w-full rounded-lg border px-2"
                          />
                        </label>
                        <label className="space-y-1">
                          <span className="font-semibold text-muted">{isEn ? "Cost %" : "التكلفة %"}</span>
                          <input
                            type="number"
                            value={whatIfInput.cost_change_pct}
                            onChange={(e) => setWhatIfInput((p) => ({ ...p, cost_change_pct: e.target.value }))}
                            className="min-h-9 w-full rounded-lg border px-2"
                          />
                        </label>
                        <label className="space-y-1">
                          <span className="font-semibold text-muted">{isEn ? "Waste saved %" : "إنقاذ هالك %"}</span>
                          <input
                            type="number"
                            value={whatIfInput.markdown_recovery_pct}
                            onChange={(e) => setWhatIfInput((p) => ({ ...p, markdown_recovery_pct: e.target.value }))}
                            className="min-h-9 w-full rounded-lg border px-2"
                          />
                        </label>
                      </div>
                      <button
                        type="button"
                        disabled={busy === "whatif"}
                        onClick={() => void handleRunWhatIf()}
                        className="min-h-10 w-full rounded-xl bg-brand text-xs font-bold text-white"
                      >
                        {isEn ? "Simulate Impact" : "احسب الأثر"}
                      </button>
                      {whatIfResult && (
                        <div className="rounded-xl bg-canvas p-3 text-xs font-bold">
                          {isEn ? "Projected Contribution:" : "ربح المساهمة المتوقع:"}{" "}
                          <span className="text-brand">{whatIfResult.projected_contribution_profit_egp} EGP</span>{" "}
                          ({Number(whatIfResult.profit_delta_egp) >= 0 ? "+" : ""}
                          {whatIfResult.profit_delta_egp})
                        </div>
                      )}
                    </section>
                  </div>
                </>
              )}

              {settings && (perms.can_manage_staff || perms.can_edit_prices) && (
                <form onSubmit={(e) => void handleSaveSettings(e)} className="fw-card space-y-4 p-5">
                  <h3 className="text-sm font-extrabold text-ink">
                    {isEn ? "Store Financial & SLA Settings" : "إعدادات المتجر والهامش والتوصيل"}
                  </h3>
                  <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-3">
                    <label className="space-y-1">
                      <span className="font-semibold text-muted">{isEn ? "Min Margin %" : "أدنى هامش %"}</span>
                      <input
                        value={settingsDraft.min_margin_pct}
                        onChange={(e) => setSettingsDraft((p) => ({ ...p, min_margin_pct: e.target.value }))}
                        className="min-h-9 w-full rounded-lg border px-2.5"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-muted">{isEn ? "Delivery Fee (EGP)" : "رسوم التوصيل (ج.م)"}</span>
                      <input
                        value={settingsDraft.customer_delivery_fee_egp}
                        onChange={(e) => setSettingsDraft((p) => ({ ...p, customer_delivery_fee_egp: e.target.value }))}
                        className="min-h-9 w-full rounded-lg border px-2.5"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-muted">{isEn ? "Monthly Overhead (EGP)" : "مصاريف ثابتة شهرية"}</span>
                      <input
                        value={settingsDraft.monthly_fixed_overhead_egp}
                        onChange={(e) => setSettingsDraft((p) => ({ ...p, monthly_fixed_overhead_egp: e.target.value }))}
                        className="min-h-9 w-full rounded-lg border px-2.5"
                      />
                    </label>
                  </div>
                  <button
                    type="submit"
                    disabled={busy === "settings"}
                    className="min-h-10 rounded-xl bg-ink px-5 text-xs font-bold text-white"
                  >
                    {isEn ? "Save Settings" : "حفظ الإعدادات"}
                  </button>
                </form>
              )}
            </div>
          )}

          {/* TAB 2: SKU Margin Health & Receive Batch */}
          {tab === "margins" && (
            <div className="space-y-5">
              {perms.can_edit_prices && margins.length > 0 && (
                <form onSubmit={(e) => void handleReceiveBatch(e)} className="fw-card space-y-3 p-5">
                  <h3 className="text-sm font-extrabold text-ink">
                    {isEn ? "Receive New Inventory Batch" : "استلام دفعة مخزون جديدة"}
                  </h3>
                  <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-5">
                    <select
                      value={batchDraft.store_offer_id}
                      onChange={(e) => setBatchDraft((p) => ({ ...p, store_offer_id: e.target.value }))}
                      className="min-h-10 rounded-xl border bg-white px-2.5 sm:col-span-2"
                    >
                      {margins.map((m) => (
                        <option key={m.store_offer_id} value={m.store_offer_id}>
                          {pickLocalized(lang, m.name_ar, m.name_en)}
                        </option>
                      ))}
                    </select>
                    <input
                      type="number"
                      min={1}
                      required
                      placeholder={isEn ? "Qty" : "الكمية"}
                      value={batchDraft.qty}
                      onChange={(e) => setBatchDraft((p) => ({ ...p, qty: e.target.value }))}
                      className="min-h-10 rounded-xl border px-3"
                    />
                    <input
                      type="date"
                      required
                      value={batchDraft.expires_at}
                      onChange={(e) => setBatchDraft((p) => ({ ...p, expires_at: e.target.value }))}
                      className="min-h-10 rounded-xl border px-2"
                    />
                    <input
                      required
                      placeholder={isEn ? "Unit Cost" : "تكلفة الوحدة"}
                      value={batchDraft.unit_cost_egp}
                      onChange={(e) => setBatchDraft((p) => ({ ...p, unit_cost_egp: e.target.value }))}
                      className="min-h-10 rounded-xl border px-3"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={busy === "receive-batch"}
                    className="min-h-10 rounded-xl bg-safe px-5 text-xs font-bold text-white"
                  >
                    {isEn ? "Receive Batch" : "إضافة الدفعة للمخزون"}
                  </button>
                </form>
              )}

              <section className="fw-card overflow-x-auto p-4 sm:p-5">
                <table className="w-full min-w-[720px] text-xs">
                  <thead>
                    <tr className="border-b text-muted">
                      <th className="py-2 text-start">{isEn ? "Product" : "المنتج"}</th>
                      <th className="py-2 text-start">{isEn ? "Price" : "السعر"}</th>
                      <th className="py-2 text-start">{isEn ? "Cost" : "التكلفة"}</th>
                      <th className="py-2 text-start">{isEn ? "Discount %" : "خصم %"}</th>
                      <th className="py-2 text-start">{isEn ? "Margin" : "الهامش"}</th>
                      <th className="py-2 text-start">{isEn ? "Stock" : "المتاح"}</th>
                      <th className="py-2 text-start" />
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {margins.map((row) => {
                      const edit = offerEdits[row.store_offer_id] ?? {
                        price_egp: row.price_egp,
                        cost_price_egp: row.cost_price_egp,
                        markdown_pct: row.markdown_pct,
                      };
                      const badgeCls =
                        row.margin_status === "loss"
                          ? "bg-danger-soft text-danger"
                          : row.margin_status === "low_margin"
                            ? "bg-brand-soft text-brand"
                            : "bg-safe-soft text-safe";
                      return (
                        <tr key={row.store_offer_id}>
                          <td className="py-2.5 font-bold text-ink">
                            {pickLocalized(lang, row.name_ar, row.name_en)}
                          </td>
                          <td className="py-2">
                            <input
                              value={edit.price_egp}
                              disabled={!perms.can_edit_prices}
                              onChange={(e) =>
                                setOfferEdits((p) => ({
                                  ...p,
                                  [row.store_offer_id]: { ...edit, price_egp: e.target.value },
                                }))
                              }
                              className="min-h-8 w-20 rounded-lg border px-2"
                            />
                          </td>
                          <td className="py-2">
                            <input
                              value={edit.cost_price_egp}
                              disabled={!perms.can_edit_prices}
                              onChange={(e) =>
                                setOfferEdits((p) => ({
                                  ...p,
                                  [row.store_offer_id]: { ...edit, cost_price_egp: e.target.value },
                                }))
                              }
                              className="min-h-8 w-20 rounded-lg border px-2"
                            />
                          </td>
                          <td className="py-2">
                            <input
                              value={edit.markdown_pct}
                              disabled={!perms.can_edit_prices}
                              onChange={(e) =>
                                setOfferEdits((p) => ({
                                  ...p,
                                  [row.store_offer_id]: { ...edit, markdown_pct: e.target.value },
                                }))
                              }
                              className="min-h-8 w-16 rounded-lg border px-2"
                            />
                          </td>
                          <td className="py-2">
                            <span className={`rounded-full px-2.5 py-0.5 font-bold ${badgeCls}`}>
                              {row.gross_margin_pct ?? "0"}%
                            </span>
                          </td>
                          <td className="py-2 font-semibold">{row.sellable_qty}</td>
                          <td className="py-2">
                            {perms.can_edit_prices && (
                              <button
                                type="button"
                                disabled={busy === `offer-${row.store_offer_id}`}
                                onClick={() => void handleSaveOffer(row.store_offer_id)}
                                className="min-h-8 rounded-lg bg-brand px-3 font-bold text-white"
                              >
                                {isEn ? "Save" : "حفظ"}
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </section>
            </div>
          )}

          {/* TAB 3: Near-Expiry Markdowns, Waste Logs & Refund Ledger */}
          {tab === "recovery" && (
            <div className="space-y-5">
              <section className="fw-card space-y-3 p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-extrabold text-ink">
                    {isEn ? "Near-Expiry Action Center" : "مركز إنقاذ الدفعات القريبة من الانتهاء"}
                  </h3>
                  <div className="flex gap-1.5">
                    {[7, 14, 30, 180].map((h) => (
                      <button
                        key={h}
                        type="button"
                        onClick={() => setHorizonDays(h)}
                        className={`rounded-full px-3 py-1 text-xs font-bold ${
                          horizonDays === h ? "bg-brand text-white" : "border bg-white text-muted"
                        }`}
                      >
                        {h}d
                      </button>
                    ))}
                  </div>
                </div>
                {nearExpiry.length === 0 ? (
                  <p className="text-xs text-muted">
                    {isEn ? "No batches expiring within this horizon." : "لا توجد دفعات تقترب من الانتهاء خلال هذه الفترة."}
                  </p>
                ) : (
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {nearExpiry.map((b) => (
                      <div key={b.batch_id} className="flex items-center justify-between gap-2 rounded-2xl border bg-canvas/55 p-3 text-xs">
                        <div>
                          <strong className="block text-ink">{pickLocalized(lang, b.name_ar, b.name_en)}</strong>
                          <span className="text-muted">
                            {b.on_hand_qty} pcs · {b.days_until_expiry}d ·{" "}
                            <strong className="text-danger">{b.at_risk_cost_egp} EGP at risk</strong>
                          </span>
                        </div>
                        {perms.can_edit_prices && (
                          <div className="flex gap-1">
                            <button
                              type="button"
                              disabled={busy === `md-${b.store_offer_id}`}
                              onClick={() => void handleQuickMarkdown(b.store_offer_id, "20")}
                              className="rounded-lg bg-brand-soft px-2.5 py-1.5 font-bold text-brand hover:bg-brand hover:text-white"
                            >
                              -20%
                            </button>
                            <button
                              type="button"
                              disabled={busy === `md-${b.store_offer_id}`}
                              onClick={() => void handleQuickMarkdown(b.store_offer_id, "35")}
                              className="rounded-lg bg-danger-soft px-2.5 py-1.5 font-bold text-danger hover:bg-danger hover:text-white"
                            >
                              -35%
                            </button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* Append-Only Refund Adjustment Ledger */}
              <form onSubmit={(e) => void handleRecordRefund(e)} className="fw-card space-y-3 p-5">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn
                    ? "Refund & Return Ledger (Append-Only)"
                    : "دفتر المرتجعات والتسويات (غير قابل للتعديل)"}
                </h3>
                <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-4">
                  <select
                    required
                    value={refundDraft.order_id}
                    onChange={(e) =>
                      setRefundDraft((p) => ({ ...p, order_id: e.target.value, order_item_id: "" }))
                    }
                    className="min-h-10 rounded-xl border bg-white px-2.5"
                  >
                    <option value="">{isEn ? "Select order..." : "اختر طلبًا..."}</option>
                    {storeOrders.map((o) => (
                      <option key={o.id} value={o.id}>
                        {o.order_number} ({o.status})
                      </option>
                    ))}
                  </select>
                  <select
                    value={refundDraft.adjustment_type}
                    onChange={(e) => {
                      const nextType = e.target.value as RefundAdjustmentType;
                      setRefundDraft((p) => ({
                        ...p,
                        adjustment_type: nextType,
                        is_perishable: nextType === "return_to_waste",
                        inspection_passed: nextType === "return_to_stock",
                      }));
                    }}
                    className="min-h-10 rounded-xl border bg-white px-2.5"
                  >
                    {REFUND_TYPES.map((rt) => (
                      <option key={rt.value} value={rt.value}>
                        {isEn ? rt.en : rt.ar}
                      </option>
                    ))}
                  </select>
                  <select
                    value={refundDraft.order_item_id}
                    onChange={(e) => setRefundDraft((p) => ({ ...p, order_item_id: e.target.value }))}
                    className="min-h-10 rounded-xl border bg-white px-2.5"
                  >
                    <option value="">{isEn ? "Item (required for returns)" : "الصنف (مطلوب للمرتجع)"}</option>
                    {(selectedRefundOrder?.items ?? []).map((it) => (
                      <option key={it.id} value={it.id}>
                        {pickLocalized(lang, it.name_ar, it.name_en)} × {it.qty}
                      </option>
                    ))}
                  </select>
                  <input
                    value={refundDraft.sales_adjustment_egp}
                    onChange={(e) => setRefundDraft((p) => ({ ...p, sales_adjustment_egp: e.target.value }))}
                    placeholder={isEn ? "Refund EGP" : "قيمة الاسترداد ج.م"}
                    className="min-h-10 rounded-xl border px-3"
                  />
                </div>
                <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-4">
                  <input
                    type="number"
                    min={0}
                    value={refundDraft.qty}
                    onChange={(e) => setRefundDraft((p) => ({ ...p, qty: e.target.value }))}
                    placeholder={isEn ? "Qty" : "الكمية"}
                    className="min-h-10 rounded-xl border px-3"
                  />
                  <input
                    required
                    value={refundDraft.reason}
                    onChange={(e) => setRefundDraft((p) => ({ ...p, reason: e.target.value }))}
                    placeholder={isEn ? "Reason (required)" : "السبب (إلزامي)"}
                    className="min-h-10 rounded-xl border px-3 sm:col-span-2"
                  />
                  <button
                    type="submit"
                    disabled={busy === "refund" || !refundDraft.order_id}
                    className="min-h-10 rounded-xl bg-brand font-bold text-white disabled:opacity-40"
                  >
                    {isEn ? "Post Entry" : "تسجيل القيد"}
                  </button>
                </div>
                <p className="text-[11px] text-muted">
                  {isEn
                    ? "Food-safety rule: perishable returns automatically post to waste_logs AND cogs_reversal_egp (zero double-counting)."
                    : "قاعدة سلامة الغذاء: المرتجعات الطازجة تُسجَّل تلقائيًا في الهالك مع عكس تكلفة البضاعة (cogs_reversal) بدون ازدواج حساب."}
                </p>
                {refunds.length > 0 && (
                  <ul className="divide-y pt-2 text-xs">
                    {refunds.map((rf) => (
                      <li key={rf.id} className="flex flex-wrap justify-between gap-2 py-2">
                        <span>
                          <strong>{rf.adjustment_type}</strong> · {rf.order_number || rf.order_id.slice(0, 8)} ·{" "}
                          {rf.reason}
                        </span>
                        <span className="font-bold">
                          Sales -{rf.sales_adjustment_egp} / COGS rev -{rf.cogs_reversal_egp}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </form>

              <section className="fw-card space-y-2 p-5">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn ? `Recent Waste Logs (${wasteLogs.length})` : `سجل الهالك (${wasteLogs.length})`}
                </h3>
                {wasteLogs.length === 0 ? (
                  <p className="text-xs text-muted">{isEn ? "No waste entries yet." : "لا توجد سجلات هالك."}</p>
                ) : (
                  <ul className="divide-y text-xs">
                    {wasteLogs.map((w) => (
                      <li key={w.id} className="flex flex-wrap justify-between gap-2 py-2">
                        <span>
                          <strong>{pickLocalized(lang, w.product_name_ar, w.product_name_en)}</strong> × {w.qty} ({w.reason})
                        </span>
                        <strong className="text-danger">{w.total_cost_egp} EGP</strong>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          )}

          {/* TAB 4: Staff RBAC */}
          {tab === "staff" && (
            <div className="space-y-5">
              <form onSubmit={(e) => void handleAddStaff(e)} className="fw-card space-y-4 p-5">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn ? "Assign Staff Role (No-Escalation Enforced)" : "إضافة أو تحديث موظف (بحماية No-Escalation)"}
                </h3>
                <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-3">
                  <input
                    required
                    type="email"
                    dir="ltr"
                    value={newStaffEmail}
                    onChange={(e) => setNewStaffEmail(e.target.value)}
                    placeholder="staff@example.com"
                    className="min-h-10 rounded-xl border px-3"
                  />
                  <select
                    value={newStaffRole}
                    onChange={(e) => setNewStaffRole(e.target.value as StaffRoleTemplate)}
                    className="min-h-10 rounded-xl border bg-white px-2.5"
                  >
                    {ROLE_OPTIONS.map((r) => (
                      <option key={r.value} value={r.value}>
                        {isEn ? r.en : r.ar}
                      </option>
                    ))}
                  </select>
                  <button
                    type="submit"
                    disabled={busy === "add-staff"}
                    className="min-h-10 rounded-xl bg-brand font-bold text-white"
                  >
                    {isEn ? "Save Staff Role" : "حفظ الصلاحية"}
                  </button>
                </div>
                <div className="flex flex-wrap gap-2 text-[11px]">
                  {PERM_KEYS.map((pk) => {
                    const checked = Boolean(newStaffOverrides[pk.key]);
                    return (
                      <label key={pk.key} className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border bg-canvas px-3 py-1 font-semibold">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) =>
                            setNewStaffOverrides((prev) => ({ ...prev, [pk.key]: e.target.checked }))
                          }
                          className="accent-brand"
                        />
                        <span>{isEn ? pk.en : pk.ar}</span>
                      </label>
                    );
                  })}
                </div>
              </form>

              <section className="fw-card space-y-2 p-5">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn ? `Store Team (${staffList.length})` : `فريق المتجر (${staffList.length})`}
                </h3>
                <ul className="divide-y text-xs">
                  {staffList.map((m) => (
                    <li key={m.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                      <div>
                        <strong className="text-sm text-ink">{m.full_name || m.user_id.slice(0, 8)}</strong>
                        <span className="ms-2 rounded-full bg-brand-soft px-2.5 py-0.5 font-bold text-brand">
                          {m.role_template}
                        </span>
                        {!m.is_active && (
                          <span className="ms-2 rounded-full bg-danger-soft px-2 py-0.5 font-bold text-danger">
                            {isEn ? "Suspended" : "موقوف"}
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        disabled={busy === `staff-${m.id}`}
                        onClick={() => void handleToggleStaffActive(m)}
                        className="inline-flex min-h-8 items-center gap-1 rounded-lg border bg-white px-3 font-bold text-ink hover:bg-surface-subtle"
                      >
                        <CheckCircleIcon className="h-3.5 w-3.5" />
                        <span>{m.is_active ? (isEn ? "Suspend" : "إيقاف") : isEn ? "Reactivate" : "تفعيل"}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </section>
            </div>
          )}

          {/* TAB 5: Audit Log */}
          {tab === "audit" && (
            <section className="fw-card space-y-3 p-5">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? `Immutable Audit Log (${auditLogs.length})` : `سجل التدقيق غير القابل للتعديل (${auditLogs.length})`}
              </h3>
              {auditLogs.length === 0 ? (
                <p className="text-xs text-muted">{isEn ? "No audit events yet." : "لا توجد أحداث مسجلة بعد."}</p>
              ) : (
                <ul className="divide-y text-xs">
                  {auditLogs.map((a) => (
                    <li key={a.id} className="space-y-1 py-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono font-bold text-brand">{a.action}</span>
                        <span className="text-muted">
                          {a.actor_role || "system"} · {new Date(a.created_at).toLocaleString()}
                        </span>
                      </div>
                      {a.after_json && (
                        <pre dir="ltr" className="overflow-x-auto rounded-lg bg-canvas p-2 text-[10px] text-ink">
                          {JSON.stringify(a.after_json)}
                        </pre>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
