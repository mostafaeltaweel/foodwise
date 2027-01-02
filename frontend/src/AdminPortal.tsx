import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  DEFAULT_STORE_FEATURE_FLAGS,
  type AdminProfitDashboard,
  type AppErrorLogEntry,
  type AuditLogEntry,
  type CustomerCrmSummary,
  type CustomerFeedbackEntry,
  type NearExpiryBatch,
  type OfferAutomation,
  type PickerOrder,
  type PublicStore,
  type RefundAdjustment,
  type SkuMarginHealth,
  type StaffMembership,
  type StaffPermissionKey,
  type StaffRoleTemplate,
  type StoreBanner,
  type StoreExpense,
  type StoreFinanceSummary,
  type StoreOfferPromo,
  type StoreSettings,
  type SupplierPurchase,
  type TransactionLogEntry,
  type WasteLog,
  type WhatIfSimulation,
} from "./lib/api";
import type { Lang } from "./lib/i18n";
import { AdminBannersSection } from "./components/admin/AdminBannersSection";
import { AdminCatalogSection } from "./components/admin/AdminCatalogSection";
import { AdminCrmSection } from "./components/admin/AdminCrmSection";
import { AdminFinanceSection } from "./components/admin/AdminFinanceSection";
import { AdminMonitoringSection } from "./components/admin/AdminMonitoringSection";
import { AdminSettingsSection } from "./components/admin/AdminSettingsSection";
import { downloadExcelCsv } from "./lib/csvExport";
import { computeEffectivePermissions, getAllowedPortals, getPortalsForRole, ROLE_DEFAULT_PERMS } from "./lib/rbac";
import {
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
  onNavigate: (path: "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin") => void;
  onOpenAccount: () => void;
}

type AdminTab = "pnl" | "catalog" | "finance" | "crm" | "banners" | "staff" | "monitoring" | "settings";

const ROLE_OPTIONS: Array<{ value: StaffRoleTemplate; ar: string; en: string }> = [
  { value: "store_admin", ar: "مدير متجر (كامل)", en: "Store Admin" },
  { value: "catalog_pricing_manager", ar: "مدير تسعير وكتالوج", en: "Catalog & Pricing Manager" },
  { value: "dispatch_manager", ar: "مدير تشغيل وتوصيل", en: "Dispatch Manager" },
  { value: "picker_packer", ar: "محضّر طلبات (Picker)", en: "Picker / Packer" },
  { value: "delivery_driver", ar: "مندوب توصيل", en: "Delivery Driver" },
  { value: "cashier", ar: "كاشير (POS)", en: "Cashier (POS)" },
];

const PERM_KEYS: Array<{ key: StaffPermissionKey; ar: string; en: string }> = [
  { key: "can_view_costs", ar: "عرض التكلفة والأرباح", en: "View costs & P&L" },
  { key: "can_edit_prices", ar: "تعديل الأسعار والعروض", en: "Edit prices & offers" },
  { key: "can_manage_staff", ar: "إدارة الموظفين والتدقيق", en: "Manage staff & audit" },
  { key: "can_cancel_orders", ar: "إلغاء الطلبات والمطابقة", en: "Cancel orders & reconcile" },
  { key: "can_settle_cash", ar: "تسوية عهدة الكاش", en: "Settle COD cash" },
  { key: "can_operate_pos", ar: "تشغيل الكاشير (POS)", en: "Operate Store POS" },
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
  const portals = getAllowedPortals(memberships);
  const [staffDrafts, setStaffDrafts] = useState<
    Record<
      string,
      {
        role_template: StaffRoleTemplate;
        permissions_override: Partial<Record<StaffPermissionKey, boolean>>;
      }
    >
  >({});

  const [tab, setTab] = useState<AdminTab>("pnl");
  const [days, setDays] = useState<number>(30);
  const [horizonDays, setHorizonDays] = useState<number>(14);
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  // Data slices
  const [pnl, setPnl] = useState<AdminProfitDashboard | null>(null);
  const [settings, setSettings] = useState<StoreSettings | null>(null);
  const [whatIfInput, setWhatIfInput] = useState({
    price_change_pct: "0",
    cost_change_pct: "0",
    markdown_recovery_pct: "30",
  });
  const [whatIfResult, setWhatIfResult] = useState<WhatIfSimulation | null>(null);

  const [margins, setMargins] = useState<SkuMarginHealth[]>([]);
  const [nearExpiry, setNearExpiry] = useState<NearExpiryBatch[]>([]);
  const [wasteLogs, setWasteLogs] = useState<WasteLog[]>([]);
  const [refunds, setRefunds] = useState<RefundAdjustment[]>([]);
  const [storeOrders, setStoreOrders] = useState<PickerOrder[]>([]);

  const [banners, setBanners] = useState<StoreBanner[]>([]);

  const [crmCustomers, setCrmCustomers] = useState<CustomerCrmSummary[]>([]);
  const [crmOffers, setCrmOffers] = useState<StoreOfferPromo[]>([]);
  const [crmAutomations, setCrmAutomations] = useState<OfferAutomation[]>([]);

  const [financeSummary, setFinanceSummary] = useState<StoreFinanceSummary | null>(null);
  const [expenses, setExpenses] = useState<StoreExpense[]>([]);
  const [purchases, setPurchases] = useState<SupplierPurchase[]>([]);

  const [staffList, setStaffList] = useState<StaffMembership[]>([]);
  const [newStaffEmail, setNewStaffEmail] = useState("");
  const [newStaffRole, setNewStaffRole] = useState<StaffRoleTemplate>("picker_packer");
  const [newStaffOverrides, setNewStaffOverrides] = useState<
    Partial<Record<StaffPermissionKey, boolean>>
  >({});

  const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([]);
  const [transactions, setTransactions] = useState<TransactionLogEntry[]>([]);
  const [errorLogs, setErrorLogs] = useState<AppErrorLogEntry[]>([]);
  const [feedbackList, setFeedbackList] = useState<CustomerFeedbackEntry[]>([]);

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
        if (settingsRes) setSettings(settingsRes);
      } else if (tab === "catalog" && perms.can_view_costs) {
        const [mRes, neRes, wRes, refRes, ordRes, sRes] = await Promise.all([
          api.adminMargins(selectedStoreId, token),
          api.adminNearExpiry(selectedStoreId, horizonDays, token).catch(() => []),
          api.storeWasteLogs(selectedStoreId, token).catch(() => []),
          api.adminRefunds(selectedStoreId, token).catch(() => []),
          api.pickerOrders(selectedStoreId, token).catch(() => [] as PickerOrder[]),
          api.adminSettings(selectedStoreId, token).catch(() => null),
        ]);
        setMargins(mRes);
        setNearExpiry(neRes);
        setWasteLogs(wRes);
        setRefunds(refRes);
        setStoreOrders(ordRes);
        if (sRes) setSettings(sRes);
      } else if (tab === "finance" && perms.can_view_costs) {
        const [sRes, eRes, pRes, mRes] = await Promise.all([
          api.adminFinanceSummary(selectedStoreId, 30, token),
          api.adminExpenses(selectedStoreId, token, 90),
          api.adminPurchases(selectedStoreId, token, 90),
          api.adminMargins(selectedStoreId, token).catch(() => []),
        ]);
        setFinanceSummary(sRes);
        setExpenses(eRes);
        setPurchases(pRes);
        setMargins(mRes);
      } else if (tab === "crm" && (perms.can_edit_prices || perms.can_manage_staff)) {
        const [custRes, offRes, autoRes, mRes] = await Promise.all([
          api.adminCustomers(selectedStoreId, token).catch(() => []),
          api.adminPromoOffers(selectedStoreId, token).catch(() => []),
          api.adminAutomations(selectedStoreId, token).catch(() => []),
          perms.can_view_costs
            ? api.adminMargins(selectedStoreId, token).catch(() => [])
            : Promise.resolve([]),
        ]);
        setCrmCustomers(custRes);
        setCrmOffers(offRes);
        setCrmAutomations(autoRes);
        setMargins(mRes);
      } else if (tab === "banners") {
        setBanners(await api.adminBanners(selectedStoreId, token));
      } else if (tab === "staff" && perms.can_manage_staff) {
        setStaffList(await api.adminStaff(selectedStoreId, token));
      } else if (tab === "monitoring" && perms.can_manage_staff) {
        const [aRes, tRes, eRes, fRes] = await Promise.all([
          api.adminAuditLogs(selectedStoreId, token).catch(() => []),
          api.adminTransactions(selectedStoreId, token).catch(() => []),
          api.adminErrorLogs(selectedStoreId, token).catch(() => []),
          api.adminFeedback(selectedStoreId, token).catch(() => []),
        ]);
        setAuditLogs(aRes);
        setTransactions(tRes);
        setErrorLogs(eRes);
        setFeedbackList(fRes);
      } else if (tab === "settings") {
        setSettings(await api.adminSettings(selectedStoreId, token));
      }
    } catch (err) {
      setNotice({
        tone: "danger",
        text: err instanceof ApiError ? err.message : isEn ? "Failed to load data" : "تعذر تحميل البيانات",
      });
    }
  }, [activeMembership, days, horizonDays, isEn, perms, selectedStoreId, tab, token]);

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

  const handleSaveStaffDraft = async (m: StaffMembership) => {
    if (!token || !selectedStoreId) return;
    const draft = staffDrafts[m.id];
    if (!draft) return;
    setBusy(`save-staff-${m.id}`);
    setNotice(null);
    try {
      await api.updateAdminStaff(
        selectedStoreId,
        m.id,
        {
          role_template: draft.role_template,
          permissions_override: draft.permissions_override,
        },
        token,
      );
      setStaffDrafts((prev) => {
        const next = { ...prev };
        delete next[m.id];
        return next;
      });
      setNotice({
        tone: "ok",
        text: isEn
          ? `Updated permissions for ${m.full_name || "staff member"}.`
          : `تم تحديث دور وصلاحيات ${m.full_name || "الموظف"} بنجاح.`,
      });
      await loadTab();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const activeFlags = settings?.feature_flags ?? stores[0]?.feature_flags ?? DEFAULT_STORE_FEATURE_FLAGS;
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
              <h1 className="text-xl font-extrabold sm:text-2xl">BI&Admin</h1>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onNavigate("/")}
              className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
            >
              {isEn ? "Store" : "العميل"}
            </button>
            {portals.picker && (
              <button
                type="button"
                onClick={() => onNavigate("/picker")}
                className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
              >
                Picker
              </button>
            )}
            {portals.dispatch && (
              <button
                type="button"
                onClick={() => onNavigate("/dispatch")}
                className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
              >
                Dispatch
              </button>
            )}
            {portals.driver && (
              <button
                type="button"
                onClick={() => onNavigate("/driver")}
                className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
              >
                Driver & OTP
              </button>
            )}
            {portals.pos && (
              <button
                type="button"
                onClick={() => onNavigate("/pos")}
                className="min-h-10 rounded-xl border border-white/30 bg-white/10 px-3.5 text-xs font-bold text-white hover:bg-white/20"
              >
                POS
              </button>
            )}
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
              ? "All staff provisioning, catalog, and P&L views require authenticated RBAC access."
              : "إدارة المنتجات والموظفين وتقارير الأرباح محمية بتسجيل الدخول وصلاحيات RBAC."}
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
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 border-brand/30 p-8 text-center">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-soft text-brand">
            <StoreIcon className="h-7 w-7" />
          </div>
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Activate Founding Store Admin" : "تفعيل مدير المتجر المؤسس (مرة واحدة)"}
          </h2>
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
        </section>
      ) : (
        <>
          {/* 6-Tab Navigation */}
          <nav className="flex items-center gap-1.5 overflow-x-auto rounded-2xl border bg-white p-1.5 whitespace-nowrap shadow-xs">
            {(
              [
                { key: "pnl", show: perms.can_view_costs, ar: "الأرباح والتوقعات", en: "P&L & Forecast" },
                { key: "catalog", show: perms.can_view_costs, ar: "المنتجات والمخزون", en: "Products & Stock" },
                { key: "finance", show: perms.can_view_costs, ar: "المرتبات والمشتريات", en: "Finance & PO" },
                { key: "crm", show: perms.can_edit_prices || perms.can_manage_staff, ar: "العملاء والعروض", en: "CRM & Offers" },
                { key: "banners", show: perms.can_edit_prices || perms.can_manage_staff, ar: "العروض والبانرات", en: "Banners" },
                { key: "staff", show: perms.can_manage_staff, ar: "الموظفين", en: "Staff" },
                { key: "monitoring", show: perms.can_manage_staff, ar: "المراقبة والشكاوى", en: "Logs & Feedback" },
                { key: "settings", show: perms.can_manage_staff || perms.can_edit_prices, ar: "الإعدادات والتحكم", en: "Settings" },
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

          {/* TAB 1: P&L & Forecast */}
          {tab === "pnl" && perms.can_view_costs && pnl && (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-lg font-extrabold text-ink">
                  {isEn ? `Commercial P&L (${days} days)` : `ملخص الأرباح التجارية (${days} يوم)`}
                </h2>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    onClick={() =>
                      downloadExcelCsv(
                        `foodwise-pnl-${days}d.csv`,
                        ["Date", "Orders", "Gross Sales", "Discounts", "Refunds", "Net Sales", "COGS", "Gross Profit", "Shrinkage", "Contribution", "OpEx & Overhead", "Operating Profit"],
                        pnl.daily_rows.map((d) => [
                          d.day_date, d.recognized_orders_count, d.gross_sales_egp,
                          d.discounts_egp, d.refunds_egp, d.net_sales_egp, d.cogs_egp,
                          d.gross_profit_egp, d.shrinkage_egp, d.contribution_profit_egp,
                          d.prorated_overhead_egp, d.operating_profit_egp,
                        ]),
                      )
                    }
                    className="rounded-full border bg-white px-3.5 py-1 text-xs font-bold text-ink hover:bg-canvas"
                  >
                    {isEn ? "Export CSV" : "تحميل التقرير"}
                  </button>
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

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
                {[
                  { label: isEn ? "Orders" : "الطلبات", value: String(pnl.recognized_orders_count), unit: isEn ? "recognized" : "مُعترف بها", cls: "text-brand" },
                  { label: isEn ? "Net Sales" : "صافي المبيعات", value: pnl.net_sales_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-ink" },
                  { label: isEn ? "COGS" : "تكلفة البضاعة", value: pnl.cogs_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-muted" },
                  { label: isEn ? "Gross Profit" : "مجمل الربح", value: pnl.gross_profit_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-safe" },
                  { label: isEn ? "Shrinkage" : "الهالك", value: pnl.shrinkage_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-danger" },
                  { label: isEn ? "Contribution" : "ربح المساهمة", value: pnl.contribution_profit_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-brand" },
                  { label: isEn ? "Operating" : "الربح التشغيلي", value: pnl.operating_profit_egp, unit: isEn ? "EGP" : "ج.م", cls: "text-ink" },
                ].map((kpi) => (
                  <div key={kpi.label} className="fw-card p-4">
                    <span className="block text-[11px] font-bold text-muted">{kpi.label}</span>
                    <strong className={`mt-1 block text-lg font-extrabold ${kpi.cls}`}>
                      {kpi.value}
                    </strong>
                    <span className="text-[10px] text-muted">{kpi.unit}</span>
                  </div>
                ))}
              </div>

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
                        <div style={{ height: `${pct}%` }} className="w-full rounded-t-md bg-brand/85 hover:bg-brand" />
                      </div>
                    );
                  })}
                </div>
              </section>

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
            </div>
          )}

          {/* TAB 2: Products, Images, Stock & Recovery */}
          {tab === "catalog" && (
            <AdminCatalogSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              perms={perms}
              featureFlags={activeFlags}
              margins={margins}
              nearExpiry={nearExpiry}
              wasteLogs={wasteLogs}
              refunds={refunds}
              storeOrders={storeOrders}
              horizonDays={horizonDays}
              setHorizonDays={setHorizonDays}
              onRefresh={loadTab}
              onNotice={setNotice}
            />
          )}

          {/* TAB 2B: Payroll, Operating Expenses & Supplier Purchases */}
          {tab === "finance" && (
            <AdminFinanceSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              perms={perms}
              margins={margins}
              summary={financeSummary}
              expenses={expenses}
              purchases={purchases}
              onRefresh={loadTab}
              onNotice={setNotice}
            />
          )}

          {/* TAB 2C: CRM, Notifications, Targeted & Automated Offers */}
          {tab === "crm" && (
            <AdminCrmSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              customers={crmCustomers}
              offers={crmOffers}
              automations={crmAutomations}
              margins={margins}
              onRefresh={loadTab}
              onNotice={setNotice}
            />
          )}

          {/* TAB 3: Promo Banners */}
          {tab === "banners" && (
            <AdminBannersSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              perms={perms}
              banners={banners}
              onRefresh={loadTab}
              onNotice={setNotice}
            />
          )}

          {/* TAB 4: Staff & RBAC Matrix */}
          {tab === "staff" && (
            <div className="space-y-5">
              <form onSubmit={(e) => void handleAddStaff(e)} className="fw-card space-y-4 p-5 text-xs">
                <div>
                  <h3 className="text-sm font-extrabold text-ink">
                    {isEn ? "Add or Update Staff by Email" : "إضافة أو تحديث موظف وتخصيص صلاحياته"}
                  </h3>
                  <p className="mt-0.5 text-[11px] text-muted">
                    {isEn
                      ? "Pick a role template, then fine-tune individual permissions. No user can escalate above their own authority."
                      : "اختر قالب الدور ثم فعّل/أوقف أي صلاحية فردية للموظف — يحظر النظام منح صلاحية أعلى من صلاحياتك تلقائيًا."}
                  </p>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <input
                    type="email"
                    required
                    value={newStaffEmail}
                    onChange={(e) => setNewStaffEmail(e.target.value)}
                    placeholder="staff@example.com"
                    className="min-h-10 rounded-xl border px-3"
                  />
                  <select
                    value={newStaffRole}
                    onChange={(e) => {
                      setNewStaffRole(e.target.value as StaffRoleTemplate);
                      setNewStaffOverrides({});
                    }}
                    className="min-h-10 rounded-xl border bg-white px-3 font-bold"
                  >
                    {ROLE_OPTIONS.map((r) => (
                      <option key={r.value} value={r.value}>
                        {isEn ? r.en : r.ar}
                      </option>
                    ))}
                  </select>
                </div>
                {(() => {
                  const effNew = computeEffectivePermissions(newStaffRole, newStaffOverrides);
                  const newPortals = getPortalsForRole(newStaffRole, newStaffOverrides);
                  return (
                    <div className="space-y-2.5">
                      <div className="flex flex-wrap gap-2">
                        {PERM_KEYS.map((p) => {
                          const checked = effNew[p.key];
                          const actorCanGrant = Boolean(perms?.[p.key]);
                          const isOverride = typeof newStaffOverrides[p.key] === "boolean";
                          return (
                            <label
                              key={p.key}
                              className={`flex items-center gap-1.5 rounded-full border px-3 py-1.5 font-semibold transition ${
                                checked
                                  ? "border-safe/40 bg-safe-soft/60 text-safe"
                                  : "border-line bg-canvas/40 text-muted"
                              } ${!actorCanGrant ? "cursor-not-allowed opacity-50" : "cursor-pointer"}`}
                            >
                              <input
                                type="checkbox"
                                disabled={!actorCanGrant}
                                checked={checked}
                                onChange={(e) => {
                                  const nextVal = e.target.checked;
                                  const baseVal = ROLE_DEFAULT_PERMS[newStaffRole][p.key];
                                  setNewStaffOverrides((prev) => {
                                    const copy = { ...prev };
                                    if (nextVal === baseVal) delete copy[p.key];
                                    else copy[p.key] = nextVal;
                                    return copy;
                                  });
                                }}
                              />
                              <span>{isEn ? p.en : p.ar}</span>
                              {isOverride && <span className="text-[10px] font-extrabold">★</span>}
                            </label>
                          );
                        })}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                        <span className="font-bold text-muted">
                          {isEn ? "Accessible Portals:" : "البوابات المسموحة:"}
                        </span>
                        {(
                          [
                            ["POS", newPortals.pos],
                            ["Picker", newPortals.picker],
                            ["Dispatch", newPortals.dispatch],
                            ["Driver & OTP", newPortals.driver],
                            ["BI&Admin", newPortals.admin],
                          ] as const
                        )
                          .filter(([, ok]) => ok)
                          .map(([name]) => (
                            <span key={name} className="rounded-md bg-ink px-2 py-0.5 text-[10px] font-bold text-white">
                              {name}
                            </span>
                          ))}
                      </div>
                    </div>
                  );
                })()}
                <button
                  type="submit"
                  disabled={busy === "add-staff"}
                  className="min-h-10 rounded-xl bg-brand px-5 font-bold text-white"
                >
                  {isEn ? "Save Staff Member" : "حفظ الموظف"}
                </button>
              </form>

              <section className="fw-card space-y-3 p-5 text-xs">
                <h3 className="text-sm font-extrabold text-ink">
                  {isEn ? `Store Staff Matrix (${staffList.length})` : `مصفوفة صلاحيات فريق المتجر (${staffList.length})`}
                </h3>
                {staffList.map((m) => {
                  const draft = staffDrafts[m.id] ?? {
                    role_template: m.role_template,
                    permissions_override: m.permissions_override ?? {},
                  };
                  const eff = computeEffectivePermissions(draft.role_template, draft.permissions_override);
                  const memberPortals = getPortalsForRole(draft.role_template, draft.permissions_override);
                  const isDirty = Boolean(staffDrafts[m.id]);
                  return (
                    <div
                      key={m.id}
                      className="space-y-3 rounded-2xl border bg-canvas/35 p-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <strong className="text-sm text-ink">{m.full_name || m.user_id.slice(0, 8)}</strong>
                          <select
                            value={draft.role_template}
                            onChange={(e) =>
                              setStaffDrafts((prev) => ({
                                ...prev,
                                [m.id]: {
                                  role_template: e.target.value as StaffRoleTemplate,
                                  permissions_override: {},
                                },
                              }))
                            }
                            className="min-h-8 rounded-lg border bg-white px-2.5 text-xs font-bold"
                          >
                            {ROLE_OPTIONS.map((r) => (
                              <option key={r.value} value={r.value}>
                                {isEn ? r.en : r.ar}
                              </option>
                            ))}
                          </select>
                        </div>
                        <div className="flex items-center gap-2">
                          {isDirty && (
                            <button
                              type="button"
                              disabled={busy === `save-staff-${m.id}`}
                              onClick={() => void handleSaveStaffDraft(m)}
                              className="min-h-8 rounded-lg bg-brand px-3 font-bold text-white"
                            >
                              {busy === `save-staff-${m.id}` ? "…" : isEn ? "Save Changes" : "حفظ التعديل"}
                            </button>
                          )}
                          <button
                            type="button"
                            disabled={busy === `staff-${m.id}`}
                            onClick={() => void handleToggleStaffActive(m)}
                            className={`min-h-8 rounded-lg px-3 font-bold ${
                              m.is_active ? "bg-safe-soft text-safe" : "bg-danger-soft text-danger"
                            }`}
                          >
                            {m.is_active ? (isEn ? "Active" : "نشط") : isEn ? "Suspended" : "موقوف"}
                          </button>
                        </div>
                      </div>

                      <div className="flex flex-wrap gap-1.5">
                        {PERM_KEYS.map((p) => {
                          const checked = eff[p.key];
                          const actorCanGrant = Boolean(perms?.[p.key]);
                          const isOverride = typeof draft.permissions_override[p.key] === "boolean";
                          return (
                            <label
                              key={p.key}
                              className={`flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold ${
                                checked
                                  ? "border-safe/35 bg-safe-soft/50 text-safe"
                                  : "border-line bg-white text-muted"
                              } ${!actorCanGrant ? "cursor-not-allowed opacity-50" : "cursor-pointer"}`}
                            >
                              <input
                                type="checkbox"
                                disabled={!actorCanGrant}
                                checked={checked}
                                onChange={(e) => {
                                  const nextVal = e.target.checked;
                                  const baseVal = ROLE_DEFAULT_PERMS[draft.role_template][p.key];
                                  setStaffDrafts((prev) => {
                                    const nextOv = { ...draft.permissions_override };
                                    if (nextVal === baseVal) delete nextOv[p.key];
                                    else nextOv[p.key] = nextVal;
                                    return {
                                      ...prev,
                                      [m.id]: { role_template: draft.role_template, permissions_override: nextOv },
                                    };
                                  });
                                }}
                              />
                              <span>{isEn ? p.en : p.ar}</span>
                              {isOverride && <span className="text-[10px] font-extrabold">★</span>}
                            </label>
                          );
                        })}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                        <span className="font-bold text-muted">{isEn ? "Portals:" : "البوابات:"}</span>
                        {(
                          [
                            ["POS", memberPortals.pos],
                            ["Picker", memberPortals.picker],
                            ["Dispatch", memberPortals.dispatch],
                            ["Driver & OTP", memberPortals.driver],
                            ["BI&Admin", memberPortals.admin],
                          ] as const
                        )
                          .filter(([, ok]) => ok)
                          .map(([name]) => (
                            <span key={name} className="rounded bg-ink/10 px-2 py-0.5 font-bold text-ink">
                              {name}
                            </span>
                          ))}
                      </div>
                    </div>
                  );
                })}
              </section>
            </div>
          )}

          {/* TAB 5: Monitoring (Audit, Transactions, Errors & Feedback) */}
          {tab === "monitoring" && (
            <AdminMonitoringSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              auditLogs={auditLogs}
              transactions={transactions}
              errorLogs={errorLogs}
              feedbackList={feedbackList}
              onRefresh={loadTab}
              onNotice={setNotice}
            />
          )}

          {/* TAB 6: Settings & Feature Flags */}
          {tab === "settings" && (
            <AdminSettingsSection
              lang={lang}
              token={token}
              storeId={selectedStoreId}
              settings={settings}
              onSaved={(updated) => setSettings(updated)}
              onNotice={setNotice}
            />
          )}
        </>
      )}
    </div>
  );
}
