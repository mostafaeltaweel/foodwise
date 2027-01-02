import { useCallback, useEffect, useRef, useState } from "react";
import type { Html5Qrcode as Html5QrcodeInstance } from "html5-qrcode";
import {
  api,
  ApiError,
  DEFAULT_STORE_FEATURE_FLAGS,
  type OrderStatus,
  type PickerOrder,
  type PickerOrderItem,
  type PublicStore,
  type ReconciliationReport,
  type SafeSubstituteCandidate,
  type StaffMembership,
  type WasteReason,
} from "./lib/api";
import { pickLocalized, type Lang } from "./lib/i18n";
import { StaffPortalNavBar } from "./components/StaffPortalNavBar";
import {
  BarcodeScanIcon,
  CheckCircleIcon,
  CloseIcon,
  LockIcon,
  ShieldCheckIcon,
  StoreIcon,
  TrashIcon,
} from "./components/Icons";

interface PickerPortalProps {
  lang: Lang;
  token: string | null;
  stores: PublicStore[];
  storesState: "loading" | "ready" | "error";
  backendState: "warming" | "ready" | "down";
  memberships: StaffMembership[];
  hasActiveAdmin: boolean | null;
  onRetryConnection: () => void;
  onToggleLang: () => void;
  onNavigate: (path: "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin") => void;
  onOpenAccount: () => void;
}

const STATUS_FILTERS: Array<{ value: "" | OrderStatus; ar: string; en: string }> = [
  { value: "", ar: "الكل", en: "All" },
  { value: "pending", ar: "بانتظار التأكيد", en: "Pending" },
  { value: "confirmed", ar: "مؤكد", en: "Confirmed" },
  { value: "picking", ar: "قيد التحضير", en: "Picking" },
  { value: "packed", ar: "تم التغليف", en: "Packed" },
  { value: "out_for_delivery", ar: "خرج للتوصيل", en: "Out for delivery" },
  { value: "delivered", ar: "تم التسليم", en: "Delivered" },
];

const STATUS_LABELS: Record<string, { ar: string; en: string }> = {
  pending: { ar: "بانتظار التأكيد", en: "Pending" },
  confirmed: { ar: "مؤكد", en: "Confirmed" },
  picking: { ar: "قيد التحضير", en: "Picking" },
  packed: { ar: "تم التغليف", en: "Packed" },
  out_for_delivery: { ar: "خرج للتوصيل", en: "Out for delivery" },
  delivered: { ar: "تم التسليم", en: "Delivered" },
  delivery_failed: { ar: "تعذّر التسليم", en: "Failed" },
  cancelled: { ar: "ملغي", en: "Cancelled" },
};

const SUB_LABELS: Record<string, { ar: string; en: string }> = {
  proposed: { ar: "بانتظار موافقة العميل", en: "Proposed" },
  approved: { ar: "موافق عليه", en: "Approved" },
  rejected: { ar: "مرفوض", en: "Rejected" },
  replaced: { ar: "تم الاستبدال", en: "Replaced" },
};

const ROLE_LABELS: Record<string, { ar: string; en: string }> = {
  store_admin: { ar: "مدير متجر", en: "Store Admin" },
  picker_packer: { ar: "محضّر طلبات", en: "Picker" },
  dispatch_manager: { ar: "مدير توزيع", en: "Dispatch" },
  delivery_driver: { ar: "مندوب", en: "Driver" },
  catalog_pricing_manager: { ar: "تسعير وكتالوج", en: "Catalog" },
  cashier: { ar: "كاشير", en: "Cashier" },
};

const WASTE_REASONS: Array<{ value: WasteReason; ar: string; en: string }> = [
  { value: "expired", ar: "منتهي الصلاحية", en: "Expired" },
  { value: "damaged_shelf", ar: "تالف على الرف", en: "Damaged on shelf" },
  { value: "lost", ar: "مفقود", en: "Lost" },
  { value: "theft", ar: "عجز / سرقة", en: "Shrinkage / Theft" },
];

export function PickerPortal({
  lang,
  token,
  stores,
  storesState,
  backendState,
  memberships,
  hasActiveAdmin,
  onRetryConnection,
  onToggleLang,
  onNavigate,
  onOpenAccount,
}: PickerPortalProps) {
  const isEn = lang === "en";
  const allowedMemberships = memberships.filter(
    (m) =>
      m.is_active &&
      ["picker_packer", "store_admin", "dispatch_manager"].includes(m.role_template),
  );
  const [selectedStoreId, setSelectedStoreId] = useState<string>(
    allowedMemberships[0]?.store_id ?? stores[0]?.id ?? "",
  );
  const activeMembership =
    allowedMemberships.find((m) => m.store_id === selectedStoreId) ?? null;
  const activeStore = stores.find((s) => s.id === selectedStoreId) ?? null;
  const storeFlags = { ...DEFAULT_STORE_FEATURE_FLAGS, ...(activeStore?.feature_flags || {}) };

  const [statusFilter, setStatusFilter] = useState<"" | OrderStatus>("");
  const [orders, setOrders] = useState<PickerOrder[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);
  const [reconcileReport, setReconcileReport] = useState<ReconciliationReport | null>(null);

  const [barcodeDrafts, setBarcodeDrafts] = useState<Record<string, string>>({});
  const [prepaidRefs, setPrepaidRefs] = useState<Record<string, string>>({});
  const [driverDrafts, setDriverDrafts] = useState<Record<string, { name: string; phone: string }>>({});

  // Safe Substitution drawer state
  const [subTarget, setSubTarget] = useState<{ orderId: string; item: PickerOrderItem } | null>(null);
  const [subCandidates, setSubCandidates] = useState<SafeSubstituteCandidate[]>([]);
  const [subLoading, setSubLoading] = useState(false);
  const [subReason, setSubReason] = useState(
    isEn ? "Original item out of stock" : "المنتج الأصلي غير متوفر حاليًا",
  );

  // Waste modal state
  const [wasteTarget, setWasteTarget] = useState<PickerOrderItem | null>(null);
  const [wasteBatchId, setWasteBatchId] = useState<string>("");
  const [wasteQty, setWasteQty] = useState("1");
  const [wasteReason, setWasteReason] = useState<WasteReason>("damaged_shelf");
  const [wasteNotes, setWasteNotes] = useState("");

  // Camera barcode scanner modal (safe 1-key html5-qrcode config)
  const [scanTarget, setScanTarget] = useState<{ orderId: string; itemId: string; label: string } | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  const scannerRef = useRef<Html5QrcodeInstance | null>(null);

  useEffect(() => {
    if (!selectedStoreId && (allowedMemberships[0]?.store_id || stores[0]?.id)) {
      setSelectedStoreId(allowedMemberships[0]?.store_id ?? stores[0]?.id ?? "");
    }
  }, [allowedMemberships, selectedStoreId, stores]);

  const loadQueue = useCallback(async () => {
    if (!token || !selectedStoreId || !activeMembership) return;
    setLoading(true);
    setNotice(null);
    try {
      const list = await api.pickerOrders(selectedStoreId, token, statusFilter);
      setOrders(list);
    } catch (err) {
      setNotice({
        tone: "danger",
        text: err instanceof ApiError ? err.message : isEn ? "Failed to load queue" : "تعذر تحميل قائمة الطلبات",
      });
    } finally {
      setLoading(false);
    }
  }, [activeMembership, isEn, selectedStoreId, statusFilter, token]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  // Camera lifecycle with safe 1-key cameraIdOrConfig (avoids html5-qrcode transition wedge)
  useEffect(() => {
    if (!scanTarget) return;
    let disposed = false;
    let decodedOnce = false;
    setScanError(null);

    const stopCurrent = async () => {
      const inst = scannerRef.current;
      scannerRef.current = null;
      if (!inst) return;
      try {
        if (inst.isScanning) await inst.stop();
      } catch {
        // ignore cleanup race
      }
      try {
        inst.clear();
      } catch {
        // ignore cleanup race
      }
    };

    const start = async () => {
      try {
        const { Html5Qrcode, Html5QrcodeSupportedFormats } = await import("html5-qrcode");
        if (disposed) return;
        const formats = [
          Html5QrcodeSupportedFormats.EAN_13,
          Html5QrcodeSupportedFormats.EAN_8,
          Html5QrcodeSupportedFormats.UPC_A,
          Html5QrcodeSupportedFormats.UPC_E,
          Html5QrcodeSupportedFormats.CODE_128,
        ];
        const attempts: Array<MediaTrackConstraints> = [
          { facingMode: "environment" },
          { facingMode: "user" },
        ];
        let started = false;
        for (const constraint of attempts) {
          if (disposed) return;
          const inst = new Html5Qrcode("picker-barcode-camera", {
            formatsToSupport: formats,
            experimentalFeatures: { useBarCodeDetectorIfSupported: true },
            verbose: false,
          });
          scannerRef.current = inst;
          try {
            await inst.start(
              constraint,
              {
                fps: 12,
                aspectRatio: 1.777,
                videoConstraints: {
                  ...constraint,
                  width: { ideal: 1280 },
                  height: { ideal: 720 },
                },
                qrbox: (w: number, h: number) => ({
                  width: Math.min(Math.max(Math.floor(w * 0.85), 200), 320),
                  height: Math.min(Math.max(Math.floor(h * 0.44), 100), 160),
                }),
              },
              (decodedText: string) => {
                if (disposed || decodedOnce) return;
                const digits = decodedText.replace(/\D/g, "");
                if (digits.length < 8) return;
                decodedOnce = true;
                setBarcodeDrafts((prev) => ({ ...prev, [scanTarget.itemId]: digits }));
                setScanTarget(null);
              },
              () => undefined,
            );
            started = true;
            break;
          } catch {
            await stopCurrent();
          }
        }
        if (!started && !disposed) {
          setScanError(
            isEn
              ? "Camera unavailable. Check permissions or type the barcode manually."
              : "تعذر تشغيل الكاميرا. تحقق من الإذن أو أدخل الباركود يدويًا.",
          );
        }
      } catch {
        if (!disposed) {
          setScanError(
            isEn ? "Barcode scanner could not initialize." : "تعذر تهيئة ماسح الباركود.",
          );
        }
      }
    };

    void start();
    return () => {
      disposed = true;
      void stopCurrent();
    };
  }, [isEn, scanTarget]);

  const handleConfirmPrepaid = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    setBusyKey(`prepaid-${orderId}`);
    setNotice(null);
    try {
      await api.confirmStoreOrder(
        selectedStoreId,
        orderId,
        prepaidRefs[orderId]?.trim() || null,
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? "Order confirmed! Customer now sees 'Received by warehouse'."
          : "تم تأكيد استلام الطلب! يظهر للعميل الآن «تم استلام الطلب من المخزن».",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleDispatchOrder = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    const draft = driverDrafts[orderId] ?? { name: "", phone: "" };
    setBusyKey(`dispatch-${orderId}`);
    setNotice(null);
    try {
      await api.dispatchStoreOrder(
        selectedStoreId,
        orderId,
        { driver_name: draft.name.trim() || null, driver_phone: draft.phone.trim() || null },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? "Order handed to delivery! Customer sees 'Out for delivery'."
          : "تم تسليم الطلب للمندوب! يظهر للعميل الآن «مع المندوب في الطريق إليك».",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeliverOrder = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    setBusyKey(`deliver-${orderId}`);
    setNotice(null);
    try {
      await api.deliverStoreOrder(selectedStoreId, orderId, token);
      setNotice({
        tone: "ok",
        text: isEn ? "Order marked delivered!" : "تم تأكيد تسليم الطلب للعميل بنجاح!",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleCancelOrder = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    setBusyKey(`cancel-${orderId}`);
    setNotice(null);
    try {
      await api.cancelStoreOrder(selectedStoreId, orderId, "staff_cancelled", token);
      setNotice({
        tone: "warn",
        text: isEn ? "Order cancelled and stock released." : "تم إلغاء الطلب وتحرير الكمية بنجاح.",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleStartPicking = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    setBusyKey(`start-${orderId}`);
    setNotice(null);
    try {
      await api.startOrderPicking(selectedStoreId, orderId, token);
      setNotice({
        tone: "ok",
        text: isEn ? "Picking started." : "بدأ تحضير الطلب الآن.",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleAllocateItem = async (orderId: string, item: PickerOrderItem) => {
    if (!token || !selectedStoreId) return;
    const scanned = (barcodeDrafts[item.id] ?? "").trim();
    if (!scanned && storeFlags.require_barcode_scan) {
      setNotice({
        tone: "warn",
        text: isEn ? "Scan or enter the product barcode first." : "امسح أو أدخل باركود المنتج أولًا.",
      });
      return;
    }
    setBusyKey(`alloc-${item.id}`);
    setNotice(null);
    try {
      const res = await api.allocateOrderItem(
        selectedStoreId,
        orderId,
        item.id,
        { scanned_barcode: scanned },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? `Allocated ${res.picked_qty} pcs across ${res.allocations_count} FEFO batch(es).`
          : `تم تأكيد ${res.picked_qty} عبوة عبر ${res.allocations_count} دفعة (FEFO).`,
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handlePackOrder = async (orderId: string) => {
    if (!token || !selectedStoreId) return;
    setBusyKey(`pack-${orderId}`);
    setNotice(null);
    try {
      await api.packOrder(selectedStoreId, orderId, token);
      setNotice({
        tone: "ok",
        text: isEn
          ? "Order packed and financial snapshots frozen."
          : "تم إغلاق التغليف وتجميد الأسعار والتكلفة للطلب بنجاح.",
      });
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenSubstitutes = async (orderId: string, item: PickerOrderItem) => {
    if (!token || !selectedStoreId) return;
    setSubTarget({ orderId, item });
    setSubCandidates([]);
    setSubLoading(true);
    try {
      const list = await api.safeSubstitutes(selectedStoreId, orderId, item.id, token);
      setSubCandidates(list);
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
      setSubTarget(null);
    } finally {
      setSubLoading(false);
    }
  };

  const handleProposeSub = async (candidate: SafeSubstituteCandidate) => {
    if (!token || !selectedStoreId || !subTarget) return;
    setBusyKey(`sub-${candidate.store_offer_id}`);
    setNotice(null);
    try {
      await api.proposeSubstitution(
        selectedStoreId,
        subTarget.orderId,
        subTarget.item.id,
        {
          substitute_offer_id: candidate.store_offer_id,
          reason: subReason.trim() || (isEn ? "Out of stock" : "نفد المخزون"),
        },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? "Safe substitute sent for explicit customer approval."
          : "تم إرسال البديل الآمن بانتظار موافقة العميل الصريحة.",
      });
      setSubTarget(null);
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleSubmitWaste = async () => {
    if (!token || !selectedStoreId || !wasteTarget) return;
    const qtyNum = Number(wasteQty);
    if (!Number.isInteger(qtyNum) || qtyNum <= 0) return;
    setBusyKey("waste-submit");
    setNotice(null);
    try {
      await api.logStoreWaste(
        selectedStoreId,
        {
          store_offer_id: wasteTarget.store_offer_id,
          batch_id: wasteBatchId || null,
          qty: qtyNum,
          reason: wasteReason,
          notes: wasteNotes.trim() || null,
        },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn ? "Waste logged and inventory updated." : "تم تسجيل الهالك وتحديث الرصيد فورًا.",
      });
      setWasteTarget(null);
      setWasteNotes("");
      setWasteQty("1");
      await loadQueue();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  const handleReconcile = async () => {
    if (!token || !selectedStoreId) return;
    setBusyKey("reconcile");
    setNotice(null);
    try {
      const report = await api.reconcileStore(selectedStoreId, token);
      setReconcileReport(report);
      setNotice({
        tone: report.offer_drift_count > 0 ? "warn" : "ok",
        text: isEn
          ? `Reconciled: ${report.expired_reservations_released} expired hold(s) released, ${report.offer_drift_count} drifted SKU(s).`
          : `اكتملت المطابقة: تحرير ${report.expired_reservations_released} حجز منتهٍ، وعدد الأصناف غير المتطابقة ${report.offer_drift_count}.`,
      });
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-6xl flex-col space-y-5 px-4 pt-4 pb-16 sm:px-6 sm:pt-6 md:px-8">
      {/* Header */}
      <header className="relative overflow-hidden rounded-3xl bg-gradient-to-l from-[#182230] via-[#223044] to-[#15803d] p-5 text-white shadow-md sm:p-6">
        <div className="flex flex-row items-center justify-between gap-3">
          <div className="flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-white/15 backdrop-blur-xs">
              <StoreIcon className="h-6 w-6 text-white" />
            </div>
            <div>
              <h1 className="text-xl font-extrabold sm:text-2xl">Picker</h1>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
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

      <StaffPortalNavBar
        lang={lang}
        activePath="/picker"
        memberships={memberships}
        onNavigate={onNavigate}
      />

      {/* Auth / Role Gates */}
      {!token ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <LockIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "Sign in required" : "سجّل الدخول أولًا"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "The Picker portal requires an active store staff account."
              : "بوابة التحضير مخصصة لموظفي المتجر المسجلين فقط."}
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
              ? "The API server did not respond. Verify the backend deployment or retry."
              : "لم يستجب خادم الـ API حاليًا. تأكد من تشغيل الخادم ثم أعد المحاولة."}
          </p>
          <button
            type="button"
            onClick={onRetryConnection}
            className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover"
          >
            {isEn ? "Retry Connection" : "إعادة المحاولة"}
          </button>
        </section>
      ) : !activeMembership && storesState === "loading" ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <div className="mx-auto h-10 w-10 animate-spin rounded-full border-4 border-brand border-t-transparent" />
          <p className="text-sm font-bold text-muted">
            {isEn ? "Checking store queue & permissions..." : "جاري التحقق من طابور المتجر والصلاحيات…"}
          </p>
        </section>
      ) : !activeMembership ? (
        <section className="fw-card mx-auto w-full max-w-xl space-y-4 p-8 text-center">
          <ShieldCheckIcon className="mx-auto h-10 w-10 text-brand" />
          <h2 className="text-xl font-extrabold text-ink">
            {isEn ? "No picker role assigned" : "لا تملك صلاحية تحضير لهذا المتجر"}
          </h2>
          <p className="text-sm text-muted">
            {hasActiveAdmin === false
              ? isEn
                ? "This store has no administrator yet. Activate founding admin in /admin first."
                : "لم يُعيّن مدير مؤسس لهذا المتجر بعد. يمكنك التفعيل من لوحة الإدارة."
              : isEn
                ? "Ask your store administrator to add your email with the Picker role."
                : "اطلب من مدير المتجر إضافة بريدك الإلكتروني بدور محضّر طلبات (Picker)."}
          </p>
          <div className="flex flex-wrap justify-center gap-2">
            <button
              type="button"
              onClick={() => onNavigate("/admin")}
              className="min-h-11 rounded-xl bg-brand px-5 text-sm font-bold text-white hover:bg-brand-hover"
            >
              {isEn ? "Open Admin Portal" : "فتح لوحة الإدارة"}
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/")}
              className="min-h-11 rounded-xl border bg-white px-5 text-sm font-bold text-ink hover:bg-surface-subtle"
            >
              {isEn ? "Back to Store" : "العودة للتطبيق"}
            </button>
          </div>
        </section>
      ) : (
        <>
          {/* Store Controls & Queue Filters */}
          <section className="fw-card space-y-4 p-4 sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                {allowedMemberships.length > 1 && (
                  <select
                    value={selectedStoreId}
                    onChange={(e) => setSelectedStoreId(e.target.value)}
                    className="min-h-10 rounded-xl border bg-white px-3 text-xs font-bold"
                  >
                    {allowedMemberships.map((m) => (
                      <option key={m.store_id} value={m.store_id}>
                        {pickLocalized(lang, m.store_name_ar, m.store_name_en) || m.store_id}
                      </option>
                    ))}
                  </select>
                )}
                <span className="rounded-full bg-safe-soft px-3 py-1 text-xs font-bold text-safe">
                  {ROLE_LABELS[activeMembership.role_template]
                    ? isEn
                      ? ROLE_LABELS[activeMembership.role_template].en
                      : ROLE_LABELS[activeMembership.role_template].ar
                    : activeMembership.role_template}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={busyKey === "reconcile"}
                  onClick={() => void handleReconcile()}
                  className="min-h-10 rounded-xl border border-brand/30 bg-brand-soft px-4 text-xs font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
                >
                  {busyKey === "reconcile"
                    ? "…"
                    : isEn
                      ? "Reconcile Stock"
                      : "مطابقة المخزون"}
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void loadQueue()}
                  className="min-h-10 rounded-xl bg-ink px-4 text-xs font-bold text-white hover:opacity-90 disabled:opacity-50"
                >
                  {isEn ? "Refresh" : "تحديث"}
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {STATUS_FILTERS.map((st) => {
                const count =
                  st.value === ""
                    ? statusFilter === ""
                      ? orders.length
                      : null
                    : statusFilter === ""
                      ? orders.filter((o) => o.status === st.value).length
                      : statusFilter === st.value
                        ? orders.length
                        : null;
                return (
                  <button
                    key={st.value || "all"}
                    type="button"
                    onClick={() => setStatusFilter(st.value)}
                    className={`rounded-full border px-3.5 py-1.5 text-xs font-bold ${
                      statusFilter === st.value
                        ? "border-brand bg-brand text-white"
                        : "bg-white text-ink hover:border-brand"
                    }`}
                  >
                    {isEn ? st.en : st.ar}
                    {count !== null && (
                      <span
                        className={`ms-1.5 rounded-full px-1.5 py-0.5 text-[10px] ${
                          statusFilter === st.value ? "bg-white/25 text-white" : "bg-canvas text-muted"
                        }`}
                      >
                        {count}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </section>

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

          {reconcileReport && reconcileReport.drifted_offers.length > 0 && (
            <div className="rounded-2xl border border-brand/30 bg-brand-soft/60 p-4 text-xs">
              <strong className="mb-2 block text-brand">
                {isEn ? "Inventory drift detected:" : "أصناف بها فرق بين المخزون والدفعات:"}
              </strong>
              <ul className="space-y-1">
                {reconcileReport.drifted_offers.map((d) => (
                  <li key={d.store_offer_id}>
                    {d.name_ar}: Offer={d.on_hand_qty} vs Batches={d.batch_sum_qty}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* Queue Cards */}
          {loading ? (
            <div className="space-y-3">
              {[1, 2].map((i) => (
                <div key={i} className="fw-skeleton h-40 w-full rounded-3xl" />
              ))}
            </div>
          ) : orders.length === 0 ? (
            <div className="fw-card p-10 text-center text-sm text-muted">
              {isEn ? "No orders in this queue right now." : "لا توجد طلبات في هذا القسم حاليًا."}
            </div>
          ) : (
            <div className="space-y-4">
              {orders.map((order) => {
                const activeItems = order.items.filter((i) => i.substitution_status !== "replaced");
                const canPack =
                  order.status === "picking" &&
                  activeItems.length > 0 &&
                  activeItems.every(
                    (i) => i.picked_qty >= i.qty && i.substitution_status !== "proposed",
                  );

                return (
                  <article key={order.id} className="fw-card space-y-4 p-5 sm:p-6">
                    <div className="flex flex-wrap items-start justify-between gap-3 border-b pb-3">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-sm font-extrabold text-ink">
                            {order.order_number}
                          </span>
                          <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-bold text-brand">
                            {STATUS_LABELS[order.status]
                              ? isEn
                                ? STATUS_LABELS[order.status].en
                                : STATUS_LABELS[order.status].ar
                              : order.status}
                          </span>
                          <span className="rounded-full border bg-canvas px-2.5 py-0.5 text-xs font-semibold text-muted">
                            {order.payment_method === "cod"
                              ? isEn ? "COD" : "عند الاستلام"
                              : order.payment_method === "instapay"
                                ? isEn ? "InstaPay" : "إنستاباي"
                                : isEn ? "Wallet" : "محفظة"}
                          </span>
                        </div>
                        <p className="text-xs text-muted">
                          {order.district || "-"} — {order.street || "-"}
                          {order.phone ? ` · ${order.phone}` : ""}
                        </p>
                      </div>
                      <div className="w-full min-w-0 sm:w-auto sm:text-end">
                        <strong className="block whitespace-nowrap text-base font-extrabold text-brand">
                          {order.payable_total_egp} {isEn ? "EGP" : "ج.م"}
                        </strong>
                        {order.status === "pending" && (
                          <div className="mt-2 flex flex-wrap items-center justify-start gap-1.5 sm:justify-end">
                            {order.payment_method !== "cod" && (
                              <input
                                placeholder={isEn ? "Ref #" : "مرجع التحويل"}
                                value={prepaidRefs[order.id] ?? ""}
                                onChange={(e) =>
                                  setPrepaidRefs((prev) => ({ ...prev, [order.id]: e.target.value }))
                                }
                                className="min-h-9 w-28 rounded-lg border bg-white px-2 text-xs"
                              />
                            )}
                            <button
                              type="button"
                              disabled={
                                busyKey === `prepaid-${order.id}` ||
                                (order.payment_method !== "cod" && activeMembership.role_template !== "store_admin")
                              }
                              onClick={() => void handleConfirmPrepaid(order.id)}
                              className="min-h-9 rounded-lg bg-safe px-3.5 text-xs font-extrabold text-white disabled:opacity-40"
                            >
                              {order.payment_method === "cod"
                                ? isEn ? "Confirm Order" : "تأكيد استلام الطلب (مؤكد)"
                                : isEn ? "Confirm Paid" : "تأكيد التحصيل والطلب"}
                            </button>
                            {activeMembership.effective_permissions.can_cancel_orders && (
                              <button
                                type="button"
                                disabled={busyKey === `cancel-${order.id}`}
                                onClick={() => void handleCancelOrder(order.id)}
                                className="min-h-9 rounded-lg border border-danger/35 bg-white px-3 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-40"
                              >
                                {isEn ? "Cancel" : "إلغاء الطلب"}
                              </button>
                            )}
                          </div>
                        )}
                        {order.status === "confirmed" &&
                          ["picker_packer", "store_admin"].includes(activeMembership.role_template) && (
                            <div className="mt-2 flex flex-wrap items-center justify-start gap-1.5 sm:justify-end">
                              <button
                                type="button"
                                disabled={busyKey === `start-${order.id}`}
                                onClick={() => void handleStartPicking(order.id)}
                                className="min-h-9 rounded-lg bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
                              >
                                {isEn ? "Start Picking" : "بدء التحضير"}
                              </button>
                              {activeMembership.effective_permissions.can_cancel_orders && (
                                <button
                                  type="button"
                                  disabled={busyKey === `cancel-${order.id}`}
                                  onClick={() => void handleCancelOrder(order.id)}
                                  className="min-h-9 rounded-lg border border-danger/35 bg-white px-3 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-40"
                                >
                                  {isEn ? "Cancel" : "إلغاء الطلب"}
                                </button>
                              )}
                            </div>
                          )}
                        {order.status === "picking" && (
                          <button
                            type="button"
                            disabled={!canPack || busyKey === `pack-${order.id}`}
                            onClick={() => void handlePackOrder(order.id)}
                            className="mt-2 min-h-9 rounded-lg bg-safe px-4 text-xs font-bold text-white disabled:opacity-40"
                          >
                            {isEn ? "Finish Packing" : "إنهاء التحضير والتغليف"}
                          </button>
                        )}
                        {order.status === "packed" && (
                          <div className="mt-2 flex w-full max-w-full flex-wrap items-center justify-start gap-1.5 sm:justify-end">
                            <input
                              placeholder={isEn ? "Driver name" : "اسم المندوب (اختياري)"}
                              value={driverDrafts[order.id]?.name ?? ""}
                              onChange={(e) =>
                                setDriverDrafts((prev) => ({
                                  ...prev,
                                  [order.id]: { name: e.target.value, phone: prev[order.id]?.phone ?? "" },
                                }))
                              }
                              className="min-h-9 min-w-[120px] flex-1 rounded-lg border bg-white px-2 text-xs sm:w-32 sm:flex-none"
                            />
                            <input
                              dir="ltr"
                              placeholder={isEn ? "Driver phone" : "موبايل المندوب"}
                              value={driverDrafts[order.id]?.phone ?? ""}
                              onChange={(e) =>
                                setDriverDrafts((prev) => ({
                                  ...prev,
                                  [order.id]: { name: prev[order.id]?.name ?? "", phone: e.target.value },
                                }))
                              }
                              className="min-h-9 min-w-[120px] flex-1 rounded-lg border bg-white px-2 text-xs sm:w-28 sm:flex-none"
                            />
                            <button
                              type="button"
                              disabled={busyKey === `dispatch-${order.id}`}
                              onClick={() => void handleDispatchOrder(order.id)}
                              className="min-h-9 rounded-lg bg-brand px-3.5 text-xs font-extrabold text-white hover:bg-brand-hover disabled:opacity-50"
                            >
                              {isEn ? "Send to Delivery" : "تسليم للمندوب (خرج للتوصيل)"}
                            </button>
                          </div>
                        )}
                        {order.status === "out_for_delivery" && (
                          <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
                            {(order.driver_name || order.driver_phone) && (
                              <span className="text-[11px] font-bold text-muted">
                                🛵 {order.driver_name || ""} {order.driver_phone ? `· ${order.driver_phone}` : ""}
                              </span>
                            )}
                            <button
                              type="button"
                              disabled={busyKey === `deliver-${order.id}`}
                              onClick={() => void handleDeliverOrder(order.id)}
                              className="min-h-9 rounded-lg bg-safe px-4 text-xs font-extrabold text-white hover:opacity-90 disabled:opacity-50"
                            >
                              {isEn ? "Mark Delivered" : "تأكيد التسليم للعميل"}
                            </button>
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Items */}
                    <div className="space-y-3">
                      {order.items.map((item) => {
                        const isReplaced = item.substitution_status === "replaced";
                        const isDone = item.picked_qty >= item.qty;
                        const label = pickLocalized(lang, item.name_ar, item.name_en);
                        return (
                          <div
                            key={item.id}
                            className={`space-y-2.5 rounded-2xl border p-3.5 text-xs ${
                              isReplaced
                                ? "bg-surface-subtle/60 opacity-60"
                                : isDone
                                  ? "border-safe/35 bg-safe-soft/45"
                                  : "bg-canvas/45"
                            }`}
                          >
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <div className="space-y-0.5">
                                <div className="flex flex-wrap items-center gap-2">
                                  <strong className="text-sm text-ink">{label}</strong>
                                  <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-bold text-ink">
                                    {item.picked_qty}/{item.qty}
                                  </span>
                                  {item.substitution_status !== "none" && (
                                    <span className="rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-bold text-brand">
                                      {SUB_LABELS[item.substitution_status]
                                        ? isEn
                                          ? SUB_LABELS[item.substitution_status].en
                                          : SUB_LABELS[item.substitution_status].ar
                                        : item.substitution_status}
                                    </span>
                                  )}
                                </div>
                                <p className="flex flex-wrap items-center gap-x-2 text-[11px] text-muted">
                                  <span dir="ltr" className="font-mono">
                                    Barcode: {item.barcode || "—"}
                                  </span>
                                  <span>·</span>
                                  <span className="whitespace-nowrap font-bold text-ink">
                                    {item.unit_price_egp} {isEn ? "EGP" : "ج.م"}
                                  </span>
                                </p>
                              </div>
                              {order.status === "picking" && !isReplaced && !isDone && (
                                <div className="flex flex-wrap gap-1.5">
                                  {storeFlags.enable_substitutions && (
                                    <button
                                      type="button"
                                      onClick={() => void handleOpenSubstitutes(order.id, item)}
                                      className="min-h-8 rounded-lg border border-brand/35 bg-white px-2.5 text-[11px] font-bold text-brand hover:bg-brand-soft"
                                    >
                                      {isEn ? "Safe Substitute" : "بديل آمن"}
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setWasteTarget(item);
                                      setWasteBatchId(item.available_batches[0]?.id ?? "");
                                    }}
                                    className="inline-flex min-h-8 items-center gap-1 rounded-lg border border-danger/30 bg-white px-2.5 text-[11px] font-bold text-danger hover:bg-danger-soft"
                                  >
                                    <TrashIcon className="h-3.5 w-3.5" />
                                    <span>{isEn ? "Waste" : "هالك"}</span>
                                  </button>
                                </div>
                              )}
                            </div>

                            {/* FEFO Batches */}
                            {item.available_batches.length > 0 && !isReplaced && (
                              <div className="flex flex-wrap gap-1.5">
                                {item.available_batches.map((b) => (
                                  <span
                                    key={b.id}
                                    className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold ${
                                      b.derived_expiry_status === "expired"
                                        ? "bg-danger-soft text-danger"
                                        : b.derived_expiry_status === "valid"
                                          ? "bg-safe-soft text-safe"
                                          : "bg-surface-subtle text-muted"
                                    }`}
                                  >
                                    {b.lot_code || b.id.slice(0, 6)} · {b.on_hand_qty} ·{" "}
                                    {b.expires_at ?? "?"} (
                                    {b.derived_expiry_status === "valid"
                                      ? isEn ? "valid" : "سارية"
                                      : b.derived_expiry_status === "expired"
                                        ? isEn ? "expired" : "منتهية"
                                        : isEn ? "unknown" : "غير محددة"}
                                    )
                                  </span>
                                ))}
                              </div>
                            )}

                            {order.status === "picking" &&
                              !isReplaced &&
                              !isDone &&
                              item.substitution_status !== "proposed" && (
                                <div className="flex flex-wrap items-center gap-2 pt-1">
                                  {storeFlags.require_barcode_scan && (
                                    <>
                                      <input
                                        dir="ltr"
                                        placeholder={item.barcode || (isEn ? "Scan barcode" : "أدخل الباركود")}
                                        value={barcodeDrafts[item.id] ?? ""}
                                        onChange={(e) =>
                                          setBarcodeDrafts((prev) => ({
                                            ...prev,
                                            [item.id]: e.target.value,
                                          }))
                                        }
                                        className="min-h-9 min-w-[160px] flex-1 rounded-lg border bg-white px-3 font-mono text-xs"
                                      />
                                      <button
                                        type="button"
                                        onClick={() =>
                                          setScanTarget({ orderId: order.id, itemId: item.id, label })
                                        }
                                        className="inline-flex min-h-9 items-center gap-1 rounded-lg border bg-white px-3 text-xs font-bold text-ink hover:bg-surface-subtle"
                                      >
                                        <BarcodeScanIcon className="h-4 w-4 text-brand" />
                                        <span>{isEn ? "Scan" : "كاميرا"}</span>
                                      </button>
                                    </>
                                  )}
                                  <button
                                    type="button"
                                    disabled={busyKey === `alloc-${item.id}`}
                                    onClick={() => void handleAllocateItem(order.id, item)}
                                    className="inline-flex min-h-9 items-center gap-1 rounded-lg bg-safe px-4 text-xs font-bold text-white disabled:opacity-50"
                                  >
                                    <CheckCircleIcon className="h-3.5 w-3.5" />
                                    <span>
                                      {busyKey === `alloc-${item.id}`
                                        ? "…"
                                        : storeFlags.enable_fefo_batches
                                          ? isEn ? "Verify FEFO" : "تأكيد FEFO"
                                          : isEn ? "Quick Pick" : "تأكيد سريع"}
                                    </span>
                                  </button>
                                </div>
                              )}
                            {item.substitution_status === "proposed" && (
                              <p className="text-[11px] font-bold text-brand">
                                {isEn
                                  ? `Waiting for customer approval (diff: ${item.substitution_price_diff_egp} EGP).`
                                  : `بانتظار موافقة العميل على البديل (الفرق: ${item.substitution_price_diff_egp} ج.م).`}
                              </p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </>
      )}

      {/* Safe Substitute Modal */}
      {subTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-4 backdrop-blur-xs">
          <div className="fw-modal-enter w-full max-w-lg space-y-4 rounded-3xl bg-white p-5 shadow-2xl sm:p-6">
            <div className="flex items-center justify-between border-b pb-3">
              <div>
                <h3 className="text-base font-extrabold text-ink">
                  {isEn ? "5-Step Safe Substitutes" : "بدائل آمنة (فحص الحساسية الصارم)"}
                </h3>
                <p className="text-xs text-muted">
                  {pickLocalized(lang, subTarget.item.name_ar, subTarget.item.name_en)}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setSubTarget(null)}
                className="flex h-8 w-8 items-center justify-center rounded-lg border text-muted"
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </div>
            <input
              value={subReason}
              onChange={(e) => setSubReason(e.target.value)}
              placeholder={isEn ? "Reason shown to customer" : "سبب الاستبدال للعميل"}
              className="min-h-10 w-full rounded-xl border bg-canvas px-3 text-xs"
            />
            {subLoading ? (
              <div className="fw-skeleton h-24 rounded-2xl" />
            ) : subCandidates.length === 0 ? (
              <p className="rounded-2xl bg-canvas p-4 text-center text-xs text-muted">
                {isEn
                  ? "No SAFE_VERIFIED in-stock substitutes found for this household."
                  : "لا توجد بدائل متوفرة اجتازت فحص الحساسية الصارم (SAFE_VERIFIED) لهذه الأسرة."}
              </p>
            ) : (
              <ul className="max-h-72 space-y-2 overflow-y-auto">
                {subCandidates.map((c) => {
                  const diffNum = Number(c.price_diff_egp);
                  return (
                    <li
                      key={c.store_offer_id}
                      className="flex items-center justify-between gap-3 rounded-2xl border bg-canvas/50 p-3 text-xs"
                    >
                      <div>
                        <strong className="block text-ink">
                          {pickLocalized(lang, c.name_ar, c.name_en)}
                        </strong>
                        <span className="text-muted">
                          {c.sell_price_egp} {isEn ? "EGP" : "ج.م"} ·{" "}
                          <strong className={diffNum > 0 ? "text-danger" : "text-safe"}>
                            {diffNum >= 0 ? `+${c.price_diff_egp}` : c.price_diff_egp}{" "}
                            {isEn ? "EGP" : "ج.م"}
                          </strong>{" "}
                          · {c.sellable_qty} {isEn ? "avail" : "متاح"}
                        </span>
                      </div>
                      <button
                        type="button"
                        disabled={busyKey === `sub-${c.store_offer_id}`}
                        onClick={() => void handleProposeSub(c)}
                        className="min-h-9 shrink-0 rounded-xl bg-brand px-3.5 text-xs font-bold text-white"
                      >
                        {isEn ? "Propose" : "إرسال"}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      )}

      {/* Waste Modal */}
      {wasteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-4 backdrop-blur-xs">
          <div className="fw-modal-enter w-full max-w-md space-y-4 rounded-3xl bg-white p-5 shadow-2xl">
            <div className="flex items-center justify-between border-b pb-3">
              <h3 className="text-base font-extrabold text-ink">
                {isEn ? "Log Shelf Waste / Shrinkage" : "تسجيل هالك / تالف"}
              </h3>
              <button
                type="button"
                onClick={() => setWasteTarget(null)}
                className="flex h-8 w-8 items-center justify-center rounded-lg border text-muted"
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </div>
            <p className="text-xs font-bold text-ink">
              {pickLocalized(lang, wasteTarget.name_ar, wasteTarget.name_en)}
            </p>
            <div className="grid grid-cols-2 gap-2 text-xs">
              <select
                value={wasteReason}
                onChange={(e) => setWasteReason(e.target.value as WasteReason)}
                className="min-h-10 rounded-xl border bg-white px-2.5"
              >
                {WASTE_REASONS.map((r) => (
                  <option key={r.value} value={r.value}>
                    {isEn ? r.en : r.ar}
                  </option>
                ))}
              </select>
              <input
                type="number"
                min={1}
                value={wasteQty}
                onChange={(e) => setWasteQty(e.target.value)}
                className="min-h-10 rounded-xl border bg-white px-3"
              />
            </div>
            {wasteTarget.available_batches.length > 0 && (
              <select
                value={wasteBatchId}
                onChange={(e) => setWasteBatchId(e.target.value)}
                className="min-h-10 w-full rounded-xl border bg-white px-2.5 text-xs"
              >
                <option value="">{isEn ? "Offer level (no specific batch)" : "مستوى العرض (بدون دفعة)"}</option>
                {wasteTarget.available_batches.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.lot_code || b.id.slice(0, 6)} — {b.on_hand_qty} pcs — {b.expires_at ?? "?"}
                  </option>
                ))}
              </select>
            )}
            <input
              value={wasteNotes}
              onChange={(e) => setWasteNotes(e.target.value)}
              placeholder={isEn ? "Notes (optional)" : "ملاحظات (اختياري)"}
              className="min-h-10 w-full rounded-xl border bg-canvas px-3 text-xs"
            />
            <button
              type="button"
              disabled={busyKey === "waste-submit"}
              onClick={() => void handleSubmitWaste()}
              className="min-h-11 w-full rounded-xl bg-danger text-sm font-bold text-white"
            >
              {isEn ? "Confirm Waste Entry" : "تأكيد تسجيل الهالك"}
            </button>
          </div>
        </div>
      )}

      {/* Camera Modal */}
      {scanTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/60 p-4 backdrop-blur-xs">
          <div className="fw-modal-enter w-full max-w-md space-y-3 rounded-3xl bg-white p-5 shadow-2xl">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? `Scan: ${scanTarget.label}` : `مسح باركود: ${scanTarget.label}`}
              </h3>
              <button
                type="button"
                onClick={() => setScanTarget(null)}
                className="flex h-8 w-8 items-center justify-center rounded-lg border text-muted"
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </div>
            <div id="picker-barcode-camera" className="min-h-[220px] w-full overflow-hidden rounded-2xl bg-black" />
            {scanError && (
              <p className="rounded-xl bg-danger-soft px-3 py-2 text-xs font-semibold text-danger">
                {scanError}
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
