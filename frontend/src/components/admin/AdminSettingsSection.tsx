import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  DEFAULT_STORE_FEATURE_FLAGS,
  type StoreFeatureFlags,
  type StoreSettings,
  type SystemRestartAction,
  type SystemStatus,
} from "../../lib/api";
import type { Lang } from "../../lib/i18n";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  settings: StoreSettings | null;
  onSaved: (updated: StoreSettings) => void;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

const FLAG_META: Array<{
  key: keyof StoreFeatureFlags;
  group: "ops" | "pay" | "ui";
  ar: string;
  en: string;
  descAr: string;
  descEn: string;
}> = [
  {
    key: "enable_fefo_batches",
    group: "ops",
    ar: "تتبع دفعات الصلاحية (FEFO)",
    en: "FEFO Batch Expiry Tracking",
    descAr: "عند الإغلاق يعمل المتجر بوضع المخزون البسيط (تعديل الكمية مباشرة بدون دفعات).",
    descEn: "When OFF, store uses Simple Stock Mode (direct quantity counts).",
  },
  {
    key: "require_barcode_scan",
    group: "ops",
    ar: "إلزام مسح الباركود في التحضير",
    en: "Require Barcode Scan in /picker",
    descAr: "عند الإغلاق يظهر زر تأكيد سريع بضغطة واحدة للمحضّر.",
    descEn: "When OFF, pickers can confirm items with one tap.",
  },
  {
    key: "require_manual_order_confirm",
    group: "ops",
    ar: "تأكيد الطلبات يدويًا قبل التحضير",
    en: "Manual Order Confirmation",
    descAr: "ينزل الطلب أولًا في «بانتظار التأكيد» ليراجعه المخزن ويضغط مؤكد قبل التحضير (يظهر للعميل تم استلام الطلب).",
    descEn: "Orders land in Pending first until staff confirms before picking.",
  },
  {
    key: "enable_substitutions",
    group: "ops",
    ar: "تفعيل البدائل الآمنة",
    en: "Safe Substitutions",
    descAr: "اقتراح بدائل مفحوصة ضد الحساسية وموافقة العميل.",
    descEn: "Allow allergen-verified substitutions with customer approval.",
  },
  {
    key: "enable_cod",
    group: "pay",
    ar: "الدفع عند الاستلام (COD)",
    en: "Cash on Delivery (COD)",
    descAr: "إظهار خيار الدفع كاش في سلة الشراء.",
    descEn: "Show Cash on Delivery in checkout.",
  },
  {
    key: "enable_instapay",
    group: "pay",
    ar: "الدفع عبر InstaPay / المحفظة",
    en: "InstaPay / Mobile Wallet",
    descAr: "إظهار خيار التحويل المسبق في سلة الشراء.",
    descEn: "Show prepaid InstaPay / Wallet transfer in checkout.",
  },
  {
    key: "enable_promo_banners",
    group: "ui",
    ar: "بانر العروض أعلى المتجر",
    en: "Store Promo Banners",
    descAr: "عرض شريط العروض الترويجية في صفحة المتجر.",
    descEn: "Display promotional banner carousel on storefront.",
  },
  {
    key: "enable_automated_offers",
    group: "ui",
    ar: "العروض المؤتمتة (بعد الطلبات)",
    en: "Automated Offers & Rewards",
    descAr: "إرسال عروض وخصومات تلقائيًا للعملاء بعد أول طلب أو عدد محدد من الطلبات.",
    descEn: "Automatically issue reward offers after first or Nth delivered order.",
  },
  {
    key: "enable_meal_planner",
    group: "ui",
    ar: "مخطط الوجبات الذكي",
    en: "AI Meal Planner",
    descAr: "إظهار تبويب تخطيط الوجبات للعملاء.",
    descEn: "Show Meal Planner tab to customers.",
  },
  {
    key: "enable_ai_copilot",
    group: "ui",
    ar: "المساعد الذكي",
    en: "AI Copilot",
    descAr: "إظهار تبويب المساعد الغذائي للعملاء.",
    descEn: "Show AI Copilot tab to customers.",
  },
  {
    key: "enable_customer_feedback",
    group: "ui",
    ar: "زر آراء وملاحظات العملاء",
    en: "Customer Feedback Button",
    descAr: "إتاحة إرسال المشاكل والاقتراحات من التطبيق.",
    descEn: "Allow customers to submit feedback/bug reports.",
  },
  {
    key: "enable_client_error_logging",
    group: "ui",
    ar: "تسجيل أخطاء المتصفح تلقائيًا",
    en: "Client Error Logging",
    descAr: "إرسال أخطاء المتصفح (بدون بيانات حساسة) لسجل الأخطاء.",
    descEn: "Capture sanitized browser errors in Admin Error Logs.",
  },
  {
    key: "enable_pos",
    group: "ops",
    ar: "نظام الكاشير بالمحل (POS)",
    en: "In-Store Cashier POS (/pos)",
    descAr: "تفعيل شاشة نقطة البيع والورديات والإيصالات الحرارية المرتبطة بالمخزون والأرباح.",
    descEn: "Enable in-store POS checkout, cashier shifts, and thermal receipts.",
  },
];

export function AdminSettingsSection({ lang, token, storeId, settings, onSaved, onNotice }: Props) {
  const isEn = lang === "en";
  const [busy, setBusy] = useState(false);
  const [sysStatus, setSysStatus] = useState<SystemStatus | null>(null);
  const [sysBusy, setSysBusy] = useState<SystemRestartAction | "refresh" | null>(null);
  const [restartReason, setRestartReason] = useState("");
  const [hardConfirm, setHardConfirm] = useState("");
  const [maintDraft, setMaintDraft] = useState({ ar: "", en: "" });
  const [draft, setDraft] = useState({
    customer_delivery_fee_egp: "25.00",
    free_delivery_threshold_egp: "",
    min_order_egp: "0.00",
    store_is_open: true,
    min_margin_pct: "10.00",
    monthly_fixed_overhead_egp: "0.00",
    sla_pick_minutes: 15,
    reservation_ttl_minutes: 15,
    near_expiry_days: 7,
    feature_flags: { ...DEFAULT_STORE_FEATURE_FLAGS },
  });

  useEffect(() => {
    if (!settings) return;
    setDraft({
      customer_delivery_fee_egp: settings.customer_delivery_fee_egp,
      free_delivery_threshold_egp: settings.free_delivery_threshold_egp ?? "",
      min_order_egp: settings.min_order_egp,
      store_is_open: settings.store_is_open,
      min_margin_pct: settings.min_margin_pct,
      monthly_fixed_overhead_egp: settings.monthly_fixed_overhead_egp,
      sla_pick_minutes: settings.sla_pick_minutes,
      reservation_ttl_minutes: settings.reservation_ttl_minutes,
      near_expiry_days: settings.near_expiry_days,
      feature_flags: { ...DEFAULT_STORE_FEATURE_FLAGS, ...(settings.feature_flags || {}) },
    });
    setMaintDraft({
      ar: settings.maintenance_message_ar ?? "",
      en: settings.maintenance_message_en ?? "",
    });
  }, [settings]);

  const loadSystemStatus = useCallback(async () => {
    setSysBusy("refresh");
    try {
      const st = await api.adminSystemStatus(storeId, token);
      setSysStatus(st);
    } catch {
      // Non-store_admin users simply don't see system diagnostics
      setSysStatus(null);
    } finally {
      setSysBusy(null);
    }
  }, [storeId, token]);

  useEffect(() => {
    void loadSystemStatus();
  }, [loadSystemStatus]);

  const runSystemAction = async (
    action: SystemRestartAction,
    opts?: { maintenance_mode?: boolean },
  ) => {
    setSysBusy(action);
    onNotice(null);
    try {
      const res = await api.adminSystemRestart(
        storeId,
        {
          action,
          reason: restartReason.trim() || null,
          confirm_phrase: action === "hard_redeploy" ? hardConfirm.trim() : null,
          maintenance_mode: opts?.maintenance_mode,
          maintenance_message_ar:
            action === "force_client_reload" ? maintDraft.ar.trim() || null : undefined,
          maintenance_message_en:
            action === "force_client_reload" ? maintDraft.en.trim() || null : undefined,
        },
        token,
      );
      onNotice({ tone: "ok", text: isEn ? res.message_en : res.message_ar });
      setHardConfirm("");
      await loadSystemStatus();
      if (action === "force_client_reload") {
        // Also let current admin reload immediately only if they press the button
        if (settings) {
          onSaved({
            ...settings,
            client_app_version: res.client_app_version,
            maintenance_mode: res.maintenance_mode,
          });
        }
      }
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setSysBusy(null);
    }
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    onNotice(null);
    try {
      const updated = await api.updateAdminSettings(
        storeId,
        {
          customer_delivery_fee_egp: draft.customer_delivery_fee_egp,
          free_delivery_threshold_egp: draft.free_delivery_threshold_egp.trim() || null,
          min_order_egp: draft.min_order_egp,
          store_is_open: draft.store_is_open,
          min_margin_pct: draft.min_margin_pct,
          monthly_fixed_overhead_egp: draft.monthly_fixed_overhead_egp,
          sla_pick_minutes: Number(draft.sla_pick_minutes) || 15,
          reservation_ttl_minutes: Number(draft.reservation_ttl_minutes) || 15,
          near_expiry_days: Number(draft.near_expiry_days) || 7,
          feature_flags: draft.feature_flags,
        },
        token,
      );
      onSaved(updated);
      onNotice({
        tone: "ok",
        text: isEn
          ? "Settings & feature flags saved live!"
          : "تم حفظ الإعدادات ومفاتيح التحكم وتطبيقها فورًا!",
      });
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(false);
    }
  };

  const toggleFlag = (key: keyof StoreFeatureFlags) => {
    setDraft((p) => ({
      ...p,
      feature_flags: { ...p.feature_flags, [key]: !p.feature_flags[key] },
    }));
  };

  return (
    <form onSubmit={(e) => void handleSave(e)} className="space-y-5">
      {/* Operational & Delivery */}
      <section className="fw-card space-y-4 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Delivery, Orders & Store Status" : "التوصيل، الحد الأدنى وحالة المتجر"}
            </h3>
            <p className="text-xs text-muted">
              {isEn
                ? "Changes take effect immediately across cart & checkout."
                : "تُطبّق التغييرات فورًا على السلة والدفع للعملاء."}
            </p>
          </div>
          <button
            type="button"
            onClick={() => setDraft((p) => ({ ...p, store_is_open: !p.store_is_open }))}
            className={`min-h-10 rounded-full px-4 text-xs font-extrabold transition ${
              draft.store_is_open ? "bg-safe text-white" : "bg-danger text-white"
            }`}
          >
            {draft.store_is_open
              ? isEn ? "Store OPEN" : "المتجر مفتوح ✓"
              : isEn ? "Store CLOSED" : "المتجر مغلق مؤقتًا"}
          </button>
        </div>

        <div className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-3">
          <label className="space-y-1">
            <span className="font-bold text-muted">{isEn ? "Delivery Fee (EGP)" : "رسوم التوصيل (ج.م)"}</span>
            <input
              value={draft.customer_delivery_fee_egp}
              onChange={(e) => setDraft((p) => ({ ...p, customer_delivery_fee_egp: e.target.value }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
          <label className="space-y-1">
            <span className="font-bold text-muted">
              {isEn ? "Free Delivery Above (EGP)" : "توصيل مجاني فوق (اختياري ج.م)"}
            </span>
            <input
              value={draft.free_delivery_threshold_egp}
              placeholder={isEn ? "e.g. 500" : "مثال: 500"}
              onChange={(e) => setDraft((p) => ({ ...p, free_delivery_threshold_egp: e.target.value }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
          <label className="space-y-1">
            <span className="font-bold text-muted">{isEn ? "Minimum Order (EGP)" : "الحد الأدنى للطلب (ج.م)"}</span>
            <input
              value={draft.min_order_egp}
              onChange={(e) => setDraft((p) => ({ ...p, min_order_egp: e.target.value }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
          <label className="space-y-1">
            <span className="font-bold text-muted">{isEn ? "Min Margin %" : "أدنى هامش ربح %"}</span>
            <input
              value={draft.min_margin_pct}
              onChange={(e) => setDraft((p) => ({ ...p, min_margin_pct: e.target.value }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
          <label className="space-y-1">
            <span className="font-bold text-muted">{isEn ? "Monthly Overhead (EGP)" : "مصاريف ثابتة شهرية"}</span>
            <input
              value={draft.monthly_fixed_overhead_egp}
              onChange={(e) => setDraft((p) => ({ ...p, monthly_fixed_overhead_egp: e.target.value }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
          <label className="space-y-1">
            <span className="font-bold text-muted">{isEn ? "Pick SLA (mins)" : "مهلة التحضير (دقيقة)"}</span>
            <input
              type="number"
              min={1}
              value={draft.sla_pick_minutes}
              onChange={(e) => setDraft((p) => ({ ...p, sla_pick_minutes: Number(e.target.value) }))}
              className="min-h-10 w-full rounded-xl border px-3"
            />
          </label>
        </div>
      </section>

      {/* Feature Flags */}
      <section className="fw-card space-y-4 p-5">
        <div>
          <h3 className="text-sm font-extrabold text-ink">
            {isEn ? "Modular Feature Switches (ON / OFF)" : "تفعيل وإيقاف ميزات التطبيق (Feature Flags)"}
          </h3>
          <p className="text-xs text-muted">
            {isEn
              ? "Tailor FoodWise for simple supermarkets or full FEFO dark stores."
              : "خصّص النظام ليعمل ببساطة لسوبرماركت صغير أو بكامل قدرات FEFO لمخزن متكامل."}
          </p>
        </div>
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          {FLAG_META.map((f) => {
            const on = draft.feature_flags[f.key];
            return (
              <button
                key={f.key}
                type="button"
                onClick={() => toggleFlag(f.key)}
                className={`flex items-start justify-between gap-3 rounded-2xl border p-3.5 text-start transition ${
                  on ? "border-safe/35 bg-safe-soft/35" : "border-line bg-canvas/50"
                }`}
              >
                <div className="space-y-0.5">
                  <div className="text-xs font-extrabold text-ink">{isEn ? f.en : f.ar}</div>
                  <div className="text-[11px] text-muted">{isEn ? f.descEn : f.descAr}</div>
                </div>
                <span
                  className={`mt-0.5 shrink-0 rounded-full px-2.5 py-0.5 text-[10px] font-extrabold ${
                    on ? "bg-safe text-white" : "bg-muted/25 text-muted"
                  }`}
                >
                  {on ? "ON" : "OFF"}
                </span>
              </button>
            );
          })}
        </div>
      </section>

      <div className="flex justify-end">
        <button
          type="submit"
          disabled={busy}
          className="min-h-11 rounded-xl bg-brand px-8 text-sm font-extrabold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
        >
          {busy ? "…" : isEn ? "Save All Settings" : "حفظ جميع الإعدادات"}
        </button>
      </div>

      {/* System Recovery & Restart Center (store_admin only) */}
      <section className="fw-card space-y-4 border-brand/25 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-extrabold text-ink">
              {isEn
                ? "System Recovery & Restart Center"
                : "مركز إنعاش وإعادة تشغيل النظام (Server & Users Restart)"}
            </h3>
            <p className="text-xs text-muted">
              {isEn
                ? "Recover connections, force-reload all user apps, toggle maintenance, or trigger a full Vercel redeploy."
                : "إنعاش السيرفر والاتصالات، إجبار تطبيقات المستخدمين على التحديث، وضع الصيانة، أو إعادة تشغيل خادم Vercel."}
            </p>
          </div>
          <button
            type="button"
            disabled={sysBusy !== null}
            onClick={() => void loadSystemStatus()}
            className="min-h-9 rounded-xl border px-3 text-xs font-bold hover:bg-canvas disabled:opacity-50"
          >
            {sysBusy === "refresh" ? "…" : isEn ? "Refresh Status" : "تحديث الحالة"}
          </button>
        </div>

        {sysStatus ? (
          <>
            <div className="grid grid-cols-2 gap-2.5 text-xs sm:grid-cols-5">
              <div className="rounded-xl border bg-canvas/60 p-3">
                <div className="text-[10px] font-bold text-muted">{isEn ? "Database" : "قاعدة البيانات"}</div>
                <div className={`mt-1 text-sm font-extrabold ${sysStatus.db_ok ? "text-safe" : "text-danger"}`}>
                  {sysStatus.db_ok ? `${sysStatus.db_latency_ms} ms` : "ERR"}
                </div>
              </div>
              <div className="rounded-xl border bg-canvas/60 p-3">
                <div className="text-[10px] font-bold text-muted">{isEn ? "App Version" : "نسخة التطبيق"}</div>
                <div className="mt-1 text-sm font-extrabold text-ink">v{sysStatus.client_app_version}</div>
              </div>
              <div className="rounded-xl border bg-canvas/60 p-3">
                <div className="text-[10px] font-bold text-muted">{isEn ? "Maintenance" : "وضع الصيانة"}</div>
                <div
                  className={`mt-1 text-sm font-extrabold ${
                    sysStatus.maintenance_mode ? "text-danger" : "text-safe"
                  }`}
                >
                  {sysStatus.maintenance_mode ? (isEn ? "ON" : "مفعّل") : isEn ? "OFF" : "متوقف"}
                </div>
              </div>
              <div className="rounded-xl border bg-canvas/60 p-3">
                <div className="text-[10px] font-bold text-muted">{isEn ? "Open POS Shifts" : "ورديات POS مفتوحة"}</div>
                <div className="mt-1 text-sm font-extrabold text-ink">{sysStatus.open_pos_shifts}</div>
              </div>
              <div className="rounded-xl border bg-canvas/60 p-3">
                <div className="text-[10px] font-bold text-muted">{isEn ? "Vercel Hook" : "رابط Vercel"}</div>
                <div
                  className={`mt-1 text-sm font-extrabold ${
                    sysStatus.vercel_deploy_hook_configured ? "text-safe" : "text-muted"
                  }`}
                >
                  {sysStatus.vercel_deploy_hook_configured
                    ? isEn ? "Ready" : "جاهز"
                    : isEn ? "Not set" : "غير مضبوط"}
                </div>
              </div>
            </div>

            {sysStatus.last_system_restart_at && (
              <p className="text-[11px] text-muted">
                {isEn ? "Last restart action:" : "آخر عملية إعادة تشغيل:"}{" "}
                <span className="font-bold text-ink">
                  {new Date(sysStatus.last_system_restart_at).toLocaleString(isEn ? "en-GB" : "ar-EG")}
                </span>
              </p>
            )}

            <div className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-3">
              <label className="space-y-1">
                <span className="font-bold text-muted">
                  {isEn ? "Reason (Audit Log)" : "سبب إعادة التشغيل (للسجل)"}
                </span>
                <input
                  value={restartReason}
                  onChange={(e) => setRestartReason(e.target.value)}
                  placeholder={isEn ? "e.g. Post-update reload" : "مثال: بعد تحديث الأسعار"}
                  className="min-h-10 w-full rounded-xl border px-3"
                />
              </label>
              <label className="space-y-1">
                <span className="font-bold text-muted">
                  {isEn ? "Maintenance Message (AR)" : "رسالة الصيانة (عربي)"}
                </span>
                <input
                  value={maintDraft.ar}
                  onChange={(e) => setMaintDraft((p) => ({ ...p, ar: e.target.value }))}
                  placeholder="نحدّث النظام الآن، سنعود خلال دقيقة."
                  className="min-h-10 w-full rounded-xl border px-3"
                />
              </label>
              <label className="space-y-1">
                <span className="font-bold text-muted">
                  {isEn ? "Maintenance Message (EN)" : "رسالة الصيانة (إنجليزي)"}
                </span>
                <input
                  dir="ltr"
                  value={maintDraft.en}
                  onChange={(e) => setMaintDraft((p) => ({ ...p, en: e.target.value }))}
                  placeholder="Updating the system, back in a minute."
                  className="min-h-10 w-full rounded-xl border px-3 text-left"
                />
              </label>
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <button
                type="button"
                disabled={sysBusy !== null}
                onClick={() => void runSystemAction("soft_recovery")}
                className="min-h-11 rounded-xl border border-safe/40 bg-safe-soft px-4 text-xs font-extrabold text-safe hover:bg-safe hover:text-white disabled:opacity-50"
              >
                {sysBusy === "soft_recovery"
                  ? "…"
                  : isEn ? "Soft Server Restart" : "إنعاش السيرفر والاتصالات"}
              </button>
              <button
                type="button"
                disabled={sysBusy !== null}
                onClick={() => void runSystemAction("force_client_reload")}
                className="min-h-11 rounded-xl border border-brand/40 bg-brand-soft px-4 text-xs font-extrabold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
              >
                {sysBusy === "force_client_reload"
                  ? "…"
                  : isEn ? "Reload All Users Now" : "إعادة تشغيل تطبيق المستخدمين"}
              </button>
              <button
                type="button"
                disabled={sysBusy !== null}
                onClick={() =>
                  void runSystemAction("force_client_reload", {
                    maintenance_mode: !sysStatus.maintenance_mode,
                  })
                }
                className={`min-h-11 rounded-xl border px-4 text-xs font-extrabold disabled:opacity-50 ${
                  sysStatus.maintenance_mode
                    ? "border-safe bg-safe text-white"
                    : "border-danger/40 bg-danger-soft text-danger hover:bg-danger hover:text-white"
                }`}
              >
                {sysStatus.maintenance_mode
                  ? isEn ? "Disable Maintenance Mode" : "إنهاء وضع الصيانة"
                  : isEn ? "Enable Maintenance Mode" : "تفعيل وضع الصيانة"}
              </button>
            </div>

            <div className="rounded-2xl border border-danger/30 bg-danger-soft/30 p-3.5">
              <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
                <div className="text-xs">
                  <div className="font-extrabold text-danger">
                    {isEn ? "Full Backend Redeploy (Vercel)" : "إعادة تشغيل خادم Vercel بالكامل"}
                  </div>
                  <div className="text-[11px] text-muted">
                    {sysStatus.vercel_deploy_hook_configured
                      ? isEn
                        ? "Type RESTART then click to trigger a full rebuild (~40s)."
                        : "اكتب RESTART ثم اضغط لإعادة بناء وتشغيل السيرفر (~40 ثانية)."
                      : isEn
                        ? "Optional: set VERCEL_DEPLOY_HOOK_URL in Vercel Environment Variables."
                        : "اختياري: أضف VERCEL_DEPLOY_HOOK_URL داخل متغيرات بيئة Vercel لتفعيل هذا الزر."}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    value={hardConfirm}
                    onChange={(e) => setHardConfirm(e.target.value)}
                    placeholder="RESTART"
                    disabled={!sysStatus.vercel_deploy_hook_configured || sysBusy !== null}
                    className="min-h-10 w-28 rounded-xl border bg-white px-3 text-xs font-bold uppercase disabled:opacity-50"
                  />
                  <button
                    type="button"
                    disabled={
                      !sysStatus.vercel_deploy_hook_configured ||
                      hardConfirm.trim().toUpperCase() !== "RESTART" ||
                      sysBusy !== null
                    }
                    onClick={() => void runSystemAction("hard_redeploy")}
                    className="min-h-10 rounded-xl bg-danger px-4 text-xs font-extrabold text-white hover:opacity-90 disabled:opacity-40"
                  >
                    {sysBusy === "hard_redeploy"
                      ? "…"
                      : isEn ? "Hard Restart" : "إعادة تشغيل كاملة"}
                  </button>
                </div>
              </div>
            </div>
          </>
        ) : (
          <p className="text-xs text-muted">
            {isEn
              ? "System recovery controls are restricted to Store Administrators."
              : "أدوات إنعاش وإعادة تشغيل النظام متاحة لمدير المتجر (Store Admin) فقط."}
          </p>
        )}
      </section>
    </form>
  );
}
