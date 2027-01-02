import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type PosCatalogItem,
  type PosPaymentMethod,
  type PosSale,
  type PosSaleItem,
  type PosShift,
  type PublicStore,
  type StaffMembership,
} from "./lib/api";
import type { Lang } from "./lib/i18n";
import { downloadExcelCsv } from "./lib/csvExport";
import { getAllowedPortals } from "./lib/rbac";
import { LockIcon, SearchIcon, ShoppingBagIcon, StoreIcon } from "./components/Icons";

interface PosPortalProps {
  lang: Lang;
  token: string | null;
  stores: PublicStore[];
  memberships: StaffMembership[];
  onToggleLang: () => void;
  onNavigate: (path: "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin") => void;
  onOpenAccount: () => void;
}

interface CartLine {
  item: PosCatalogItem;
  qty: string;
  item_discount_egp: string;
}

interface HeldCart {
  id: string;
  label: string;
  lines: CartLine[];
  discount: string;
  customerQuery: string;
  savedAt: string;
}

const HELD_KEY = "fw_pos_held_carts_v1";

function loadHeldCarts(): HeldCart[] {
  try {
    const raw = localStorage.getItem(HELD_KEY);
    return raw ? (JSON.parse(raw) as HeldCart[]) : [];
  } catch {
    return [];
  }
}

function saveHeldCarts(carts: HeldCart[]) {
  try {
    localStorage.setItem(HELD_KEY, JSON.stringify(carts.slice(0, 10)));
  } catch {
    // ignore storage errors
  }
}

function toNum(v: string): number {
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

function fmtMoney(n: number): string {
  return n.toFixed(2);
}

export function PosPortal({
  lang,
  token,
  stores,
  memberships,
  onToggleLang,
  onNavigate,
  onOpenAccount,
}: PosPortalProps) {
  const isEn = lang === "en";
  const [selectedStoreId, setSelectedStoreId] = useState<string>(
    memberships[0]?.store_id ?? stores[0]?.id ?? "",
  );
  useEffect(() => {
    if (!selectedStoreId && (memberships[0]?.store_id ?? stores[0]?.id)) {
      setSelectedStoreId(memberships[0]?.store_id ?? stores[0]?.id ?? "");
    }
  }, [memberships, stores, selectedStoreId]);

  const activeMembership =
    memberships.find((m) => m.is_active && m.store_id === selectedStoreId) ?? null;
  const canOperate = Boolean(
    activeMembership?.role_template === "store_admin" ||
      activeMembership?.effective_permissions?.can_operate_pos,
  );
  const portals = getAllowedPortals(memberships);
  const storeName = useMemo(() => {
    const s = stores.find((st) => st.id === selectedStoreId);
    return (isEn ? s?.name_en || s?.name_ar : s?.name_ar) || "FoodWise POS";
  }, [stores, selectedStoreId, isEn]);

  const [view, setView] = useState<"register" | "sales" | "shifts">("register");
  const [notice, setNotice] = useState<{ tone: "ok" | "danger" | "warn"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const [activeShift, setActiveShift] = useState<PosShift | null>(null);
  const [shifts, setShifts] = useState<PosShift[]>([]);
  const [openingFloat, setOpeningFloat] = useState("500.00");
  const [showCloseModal, setShowCloseModal] = useState(false);
  const [countedCash, setCountedCash] = useState("");
  const [closeNotes, setCloseNotes] = useState("");
  const [showMoveModal, setShowMoveModal] = useState(false);
  const [moveDraft, setMoveDraft] = useState<{ type: "paid_in" | "paid_out"; amount: string; reason: string }>({
    type: "paid_in",
    amount: "",
    reason: "",
  });

  const [query, setQuery] = useState("");
  const [catalog, setCatalog] = useState<PosCatalogItem[]>([]);
  const [cart, setCart] = useState<CartLine[]>([]);
  const [heldCarts, setHeldCarts] = useState<HeldCart[]>(() => loadHeldCarts());
  const [orderDiscount, setOrderDiscount] = useState("0.00");
  const [customerQuery, setCustomerQuery] = useState("");
  const [paymentMethod, setPaymentMethod] = useState<PosPaymentMethod>("cash");
  const [tenderedCash, setTenderedCash] = useState("");
  const [splitCash, setSplitCash] = useState("0.00");
  const [splitCard, setSplitCard] = useState("0.00");
  const [splitInsta, setSplitInsta] = useState("0.00");
  const [payRef, setPayRef] = useState("");

  const [receiptSale, setReceiptSale] = useState<PosSale | null>(null);
  const [recentSales, setRecentSales] = useState<PosSale[]>([]);
  const [salesQuery, setSalesQuery] = useState("");
  const [returnTarget, setReturnTarget] = useState<{ sale: PosSale; item: PosSaleItem } | null>(null);
  const [returnQty, setReturnQty] = useState("1");
  const [returnDisp, setReturnDisp] = useState<"return_to_stock" | "return_to_waste">("return_to_waste");
  const [returnMethod, setReturnMethod] = useState<"cash" | "card" | "instapay" | "wallet">("cash");
  const [returnReason, setReturnReason] = useState("");

  const searchRef = useRef<HTMLInputElement>(null);
  const scanBufRef = useRef<{ buf: string; lastTs: number }>({ buf: "", lastTs: 0 });

  const loadCore = useCallback(async () => {
    if (!token || !selectedStoreId || !canOperate) return;
    try {
      const [sh, cat] = await Promise.all([
        api.posActiveShift(selectedStoreId, token),
        api.posCatalog(selectedStoreId, token, { limit: 60 }),
      ]);
      setActiveShift(sh);
      setCatalog(cat);
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Failed to load POS" });
    }
  }, [token, selectedStoreId, canOperate]);

  useEffect(() => {
    void loadCore();
  }, [loadCore]);

  const loadCatalog = useCallback(
    async (q: string) => {
      if (!token || !selectedStoreId || !canOperate) return;
      try {
        const list = await api.posCatalog(selectedStoreId, token, { q: q.trim() || undefined, limit: 60 });
        setCatalog(list);
      } catch {
        // silent search failure
      }
    },
    [token, selectedStoreId, canOperate],
  );

  useEffect(() => {
    const t = window.setTimeout(() => void loadCatalog(query), 200);
    return () => window.clearTimeout(t);
  }, [query, loadCatalog]);

  const loadSales = useCallback(
    async (q?: string) => {
      if (!token || !selectedStoreId || !canOperate) return;
      try {
        setRecentSales(await api.posSales(selectedStoreId, token, q, 40));
      } catch (err) {
        setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
      }
    },
    [token, selectedStoreId, canOperate],
  );

  const loadShifts = useCallback(async () => {
    if (!token || !selectedStoreId || !canOperate) return;
    try {
      setShifts(await api.posShifts(selectedStoreId, token, 40));
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    }
  }, [token, selectedStoreId, canOperate]);

  useEffect(() => {
    if (view === "sales") void loadSales(salesQuery);
    if (view === "shifts") void loadShifts();
  }, [view, loadSales, loadShifts, salesQuery]);

  const addToCart = useCallback(
    (item: PosCatalogItem) => {
      if (item.sellable_qty <= 0) {
        setNotice({
          tone: "warn",
          text: isEn ? `Out of stock: ${item.name_en || item.name_ar}` : `نفذ المخزون: ${item.name_ar}`,
        });
        return;
      }
      setCart((prev) => {
        const idx = prev.findIndex((c) => c.item.store_offer_id === item.store_offer_id);
        if (idx >= 0) {
          const next = [...prev];
          const newQty = toNum(next[idx].qty) + 1;
          next[idx] = { ...next[idx], qty: String(Number(newQty.toFixed(3))) };
          return next;
        }
        return [...prev, { item, qty: "1", item_discount_egp: "0.00" }];
      });
    },
    [isEn],
  );

  const handleBarcodeHit = useCallback(
    async (code: string) => {
      if (!token || !selectedStoreId || !code.trim()) return;
      try {
        const hits = await api.posCatalog(selectedStoreId, token, { barcode: code.trim(), limit: 5 });
        if (hits[0]) {
          addToCart(hits[0]);
          setNotice({
            tone: "ok",
            text: isEn ? `Added: ${hits[0].name_en || hits[0].name_ar}` : `تمت إضافة: ${hits[0].name_ar}`,
          });
        } else {
          setNotice({
            tone: "warn",
            text: isEn ? `Barcode not found: ${code}` : `لم يتم العثور على باركود: ${code}`,
          });
        }
      } catch (err) {
        setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Scan error" });
      }
    },
    [token, selectedStoreId, addToCart, isEn],
  );

  // Global USB / Bluetooth HID Barcode Scanner listener
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isInput =
        target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT");
      if (isInput || showCloseModal || showMoveModal || returnTarget || receiptSale) return;
      const now = Date.now();
      if (e.key === "Enter") {
        const code = scanBufRef.current.buf;
        scanBufRef.current = { buf: "", lastTs: 0 };
        if (code.length >= 4) {
          e.preventDefault();
          void handleBarcodeHit(code);
        }
        return;
      }
      if (e.key.length === 1 && /^[0-9A-Za-z-]$/.test(e.key)) {
        if (now - scanBufRef.current.lastTs > 90) {
          scanBufRef.current.buf = e.key;
        } else {
          scanBufRef.current.buf += e.key;
        }
        scanBufRef.current.lastTs = now;
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleBarcodeHit, showCloseModal, showMoveModal, returnTarget, receiptSale]);

  const totals = useMemo(() => {
    let gross = 0;
    let lineDisc = 0;
    for (const c of cart) {
      const lineGross = toNum(c.qty) * toNum(c.item.price_egp);
      gross += lineGross;
      lineDisc += Math.min(lineGross, toNum(c.item_discount_egp));
    }
    const orderDisc = Math.min(Math.max(0, gross - lineDisc), toNum(orderDiscount));
    const net = Math.max(0, gross - lineDisc - orderDisc);
    const cashTender = tenderedCash.trim() ? toNum(tenderedCash) : paymentMethod === "cash" ? net : toNum(splitCash);
    const change =
      paymentMethod === "cash"
        ? Math.max(0, cashTender - net)
        : paymentMethod === "split"
          ? Math.max(0, cashTender - toNum(splitCash))
          : 0;
    return { gross, disc: lineDisc + orderDisc, net, change };
  }, [cart, orderDiscount, tenderedCash, paymentMethod, splitCash]);

  const handleOpenShift = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !selectedStoreId) return;
    setBusy(true);
    try {
      const sh = await api.posOpenShift(
        selectedStoreId,
        { opening_float_egp: toNum(openingFloat).toFixed(2) },
        token,
      );
      setActiveShift(sh);
      setNotice({ tone: "ok", text: isEn ? "Shift opened!" : "تم فتح الوردية بنجاح!" });
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(false);
    }
  };

  const handleCashMovement = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !selectedStoreId || !activeShift) return;
    setBusy(true);
    try {
      await api.posRecordCashMovement(
        selectedStoreId,
        activeShift.id,
        {
          movement_type: moveDraft.type,
          amount_egp: toNum(moveDraft.amount).toFixed(2),
          reason: moveDraft.reason.trim(),
        },
        token,
      );
      setShowMoveModal(false);
      setMoveDraft({ type: "paid_in", amount: "", reason: "" });
      await loadCore();
      setNotice({ tone: "ok", text: isEn ? "Drawer movement recorded." : "تم تسجيل حركة الدرج." });
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(false);
    }
  };

  const handleCloseShift = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !selectedStoreId || !activeShift) return;
    setBusy(true);
    try {
      const closed = await api.posCloseShift(
        selectedStoreId,
        activeShift.id,
        { counted_cash_egp: toNum(countedCash).toFixed(2), notes: closeNotes.trim() || null },
        token,
      );
      setActiveShift(null);
      setShowCloseModal(false);
      setCountedCash("");
      setCloseNotes("");
      setNotice({
        tone: "ok",
        text: isEn
          ? `Shift closed (Variance: ${closed.variance_egp ?? "0.00"} EGP)`
          : `تم تقفيل الوردية (الفرق: ${closed.variance_egp ?? "0.00"} ج.م)`,
      });
      await loadShifts();
      setView("shifts");
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(false);
    }
  };

  const handleHoldCart = () => {
    if (cart.length === 0) return;
    const held: HeldCart = {
      id: String(Date.now()),
      label: customerQuery.trim() || `${cart.length} ${isEn ? "items" : "أصناف"} · ${fmtMoney(totals.net)}`,
      lines: cart,
      discount: orderDiscount,
      customerQuery,
      savedAt: new Date().toLocaleTimeString(isEn ? "en-GB" : "ar-EG", { hour: "2-digit", minute: "2-digit" }),
    };
    const next = [held, ...heldCarts].slice(0, 10);
    setHeldCarts(next);
    saveHeldCarts(next);
    setCart([]);
    setOrderDiscount("0.00");
    setCustomerQuery("");
    setNotice({ tone: "ok", text: isEn ? "Cart parked." : "تم تعليق الفاتورة." });
  };

  const handleResumeCart = (id: string) => {
    const target = heldCarts.find((h) => h.id === id);
    if (!target) return;
    setCart(target.lines);
    setOrderDiscount(target.discount);
    setCustomerQuery(target.customerQuery);
    const next = heldCarts.filter((h) => h.id !== id);
    setHeldCarts(next);
    saveHeldCarts(next);
  };

  const handleCheckout = async () => {
    if (!token || !selectedStoreId || !activeShift || cart.length === 0) return;
    setBusy(true);
    setNotice(null);
    try {
      const sale = await api.posCreateSale(
        selectedStoreId,
        {
          shift_id: activeShift.id,
          items: cart.map((c) => ({
            store_offer_id: c.item.store_offer_id,
            qty: toNum(c.qty).toFixed(3),
            item_discount_egp: toNum(c.item_discount_egp).toFixed(2),
          })),
          discount_egp: toNum(orderDiscount).toFixed(2),
          payment_method: paymentMethod,
          cash_paid_egp: paymentMethod === "split" ? toNum(splitCash).toFixed(2) : "0.00",
          card_paid_egp: paymentMethod === "split" ? toNum(splitCard).toFixed(2) : "0.00",
          instapay_paid_egp: paymentMethod === "split" ? toNum(splitInsta).toFixed(2) : "0.00",
          tendered_cash_egp:
            paymentMethod === "cash" && tenderedCash.trim()
              ? toNum(tenderedCash).toFixed(2)
              : paymentMethod === "split" && tenderedCash.trim()
                ? toNum(tenderedCash).toFixed(2)
                : null,
          payment_reference: payRef.trim() || null,
          customer_query: customerQuery.trim() || null,
        },
        token,
      );
      setReceiptSale(sale);
      setCart([]);
      setOrderDiscount("0.00");
      setTenderedCash("");
      setPayRef("");
      setCustomerQuery("");
      await loadCore();
      searchRef.current?.focus();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Sale failed" });
    } finally {
      setBusy(false);
    }
  };

  const handleReturnSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !selectedStoreId || !returnTarget) return;
    setBusy(true);
    try {
      const res = await api.posCreateReturn(
        selectedStoreId,
        returnTarget.sale.id,
        {
          sale_item_id: returnTarget.item.id,
          shift_id: activeShift?.id ?? null,
          qty: toNum(returnQty).toFixed(3),
          disposition: returnDisp,
          refund_method: returnMethod,
          reason: returnReason.trim(),
        },
        token,
      );
      setNotice({
        tone: "ok",
        text: isEn
          ? `Refund processed: ${res.sales_adjustment_egp} EGP`
          : `تم تسجيل المرتجع بنجاح: ${res.sales_adjustment_egp} ج.م`,
      });
      setReturnTarget(null);
      setReturnReason("");
      await loadSales(salesQuery);
      await loadCore();
    } catch (err) {
      setNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Return error" });
    } finally {
      setBusy(false);
    }
  };

  if (!token) {
    return (
      <div className="mx-auto flex min-h-[70vh] max-w-md flex-col items-center justify-center gap-4 p-6 text-center">
        <LockIcon className="h-10 w-10 text-brand" />
        <h1 className="text-xl font-extrabold text-ink">
          {isEn ? "Sign in to open Store POS" : "سجّل الدخول لفتح نظام الكاشير (POS)"}
        </h1>
        <button
          type="button"
          onClick={onOpenAccount}
          className="min-h-11 rounded-xl bg-brand px-6 text-sm font-extrabold text-white"
        >
          {isEn ? "Sign in" : "تسجيل الدخول"}
        </button>
      </div>
    );
  }

  if (!canOperate) {
    return (
      <div className="mx-auto flex min-h-[70vh] max-w-md flex-col items-center justify-center gap-4 p-6 text-center">
        <LockIcon className="h-10 w-10 text-danger" />
        <h1 className="text-lg font-extrabold text-ink">
          {isEn ? "Cashier POS access required" : "هذه الشاشة مخصصة للكاشير ومدير المتجر"}
        </h1>
        <button
          type="button"
          onClick={() => onNavigate("/")}
          className="min-h-10 rounded-xl border px-5 text-xs font-bold"
        >
          {isEn ? "Back to App" : "العودة للتطبيق"}
        </button>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-3 sm:p-5 print:p-0">
      <style>{`@media print { .no-print { display: none !important; } .print-receipt { display: block !important; width: 78mm !important; margin: 0 auto !important; border: none !important; box-shadow: none !important; } }`}</style>

      {/* Header */}
      <header className="no-print rounded-3xl bg-gradient-to-l from-brand to-[#d95200] p-4 text-white shadow-sm sm:p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-white/15">
              <StoreIcon className="h-6 w-6" />
            </div>
            <div>
              <h1 className="text-lg font-extrabold sm:text-xl">POS</h1>
              {activeShift && (
                <p className="text-[11px] font-bold text-white/85">
                  {activeShift.expected_cash_egp !== null
                    ? `${isEn ? "Expected:" : "المتوقع:"} ${activeShift.expected_cash_egp} EGP · #${activeShift.sales_count}`
                    : `${isEn ? "Open shift" : "وردية مفتوحة"} · #${activeShift.sales_count}`}
                </p>
              )}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {(
              [
                { p: "/", show: true, label: isEn ? "Store" : "العميل" },
                { p: "/picker", show: portals.picker, label: "Picker" },
                { p: "/dispatch", show: portals.dispatch, label: "Dispatch" },
                { p: "/driver", show: portals.driver, label: "Driver & OTP" },
                { p: "/admin", show: portals.admin, label: "BI&Admin" },
              ] as const
            )
              .filter((b) => b.show)
              .map((b) => (
                <button
                  key={b.p}
                  type="button"
                  onClick={() => onNavigate(b.p)}
                  className="min-h-9 rounded-xl border border-white/30 bg-white/10 px-3 font-bold hover:bg-white/20"
                >
                  {b.label}
                </button>
              ))}
            <button
              type="button"
              onClick={onToggleLang}
              className="min-h-9 rounded-xl border border-white/30 bg-white/15 px-3 font-extrabold"
            >
              {isEn ? "AR" : "EN"}
            </button>
          </div>
        </div>
      </header>

      {notice && (
        <div
          className={`no-print rounded-2xl border px-4 py-2.5 text-xs font-bold ${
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

      {/* Open Shift Prompt or Shift Controls */}
      {!activeShift ? (
        <form onSubmit={(e) => void handleOpenShift(e)} className="no-print fw-card mx-auto max-w-md space-y-3 p-6 text-center">
          <h2 className="text-base font-extrabold text-ink">
            {isEn ? "Open Cashier Shift" : "فتح وردية كاشير جديدة"}
          </h2>
          <label className="block space-y-1 text-start text-xs">
            <span className="font-bold text-muted">
              {isEn ? "Opening Drawer Float (EGP)" : "رصيد العهدة بالدرج (ج.م)"}
            </span>
            <input
              value={openingFloat}
              onChange={(e) => setOpeningFloat(e.target.value)}
              className="min-h-11 w-full rounded-xl border px-3 text-base font-extrabold"
            />
          </label>
          <button
            type="submit"
            disabled={busy}
            className="min-h-11 w-full rounded-xl bg-brand text-sm font-extrabold text-white disabled:opacity-50"
          >
            {busy ? "…" : isEn ? "Open Shift & Start Selling" : "فتح الوردية وبدء البيع"}
          </button>
        </form>
      ) : (
        <div className="no-print flex flex-wrap items-center justify-between gap-2 rounded-2xl border bg-white p-2.5 shadow-xs">
          <div className="flex flex-wrap gap-1.5">
            {(
              [
                ["register", isEn ? "Register" : "الكاشير"],
                ["sales", isEn ? "Receipts & Returns" : "الفواتير والمرتجعات"],
                ["shifts", isEn ? "Shifts / Z-Report" : "الورديات / Z-Report"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setView(k)}
                className={`min-h-9 rounded-xl px-3.5 text-xs font-extrabold ${
                  view === k ? "bg-ink text-white" : "bg-canvas text-ink hover:bg-brand-soft"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => setShowMoveModal(true)}
              className="min-h-9 rounded-xl border px-3 text-xs font-bold hover:bg-canvas"
            >
              {isEn ? "Cash In / Out" : "حركة درج"}
            </button>
            <button
              type="button"
              onClick={() => {
                // Blind Cash Drop: cashier counts cash blindly when expected_cash_egp is masked
                setCountedCash("");
                setShowCloseModal(true);
              }}
              className="min-h-9 rounded-xl bg-danger-soft px-3 text-xs font-extrabold text-danger hover:bg-danger hover:text-white"
            >
              {isEn ? "Close Shift (Z-Report)" : "تقفيل الوردية"}
            </button>
          </div>
        </div>
      )}

      {/* Register View */}
      {activeShift && view === "register" && (
        <div className="no-print grid grid-cols-1 gap-4 lg:grid-cols-12">
          {/* Products Grid */}
          <div className="space-y-3 lg:col-span-7">
            <div className="fw-card flex items-center gap-2 p-2.5">
              <SearchIcon className="h-4.5 w-4.5 shrink-0 text-muted" />
              <input
                ref={searchRef}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && /^\d{6,14}$/.test(query.trim())) {
                    e.preventDefault();
                    void handleBarcodeHit(query.trim());
                    setQuery("");
                  }
                }}
                placeholder={
                  isEn
                    ? "Search product or scan barcode (USB scanner ready)…"
                    : "ابحث بالاسم أو امسح الباركود (يدعم مسدس الباركود مباشرة)…"
                }
                className="min-h-10 w-full bg-transparent text-sm font-medium outline-none"
              />
            </div>

            {heldCarts.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {heldCarts.map((h) => (
                  <button
                    key={h.id}
                    type="button"
                    onClick={() => handleResumeCart(h.id)}
                    className="rounded-xl border border-brand/30 bg-brand-soft px-3 py-1.5 text-xs font-bold text-brand"
                  >
                    {isEn ? "Resume:" : "استرجاع:"} {h.label} ({h.savedAt})
                  </button>
                ))}
              </div>
            )}

            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
              {catalog.map((it) => (
                <button
                  key={it.store_offer_id}
                  type="button"
                  onClick={() => addToCart(it)}
                  className={`fw-card flex flex-col justify-between gap-2 p-3 text-start transition hover:border-brand ${
                    it.sellable_qty <= 0 ? "opacity-50" : ""
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    {it.image_url ? (
                      <img src={it.image_url} alt="" className="h-11 w-11 rounded-xl object-cover" />
                    ) : (
                      <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-canvas">
                        <ShoppingBagIcon className="h-5 w-5 text-muted" />
                      </div>
                    )}
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-extrabold ${
                        it.sellable_qty > 5
                          ? "bg-safe-soft text-safe"
                          : it.sellable_qty > 0
                            ? "bg-brand-soft text-brand"
                            : "bg-danger-soft text-danger"
                      }`}
                    >
                      {it.sellable_qty}
                    </span>
                  </div>
                  <div>
                    <div className="line-clamp-2 text-xs font-extrabold text-ink">
                      {isEn ? it.name_en || it.name_ar : it.name_ar}
                    </div>
                    <div className="mt-1 text-sm font-extrabold text-brand">
                      {it.price_egp} {isEn ? "EGP" : "ج.م"}
                    </div>
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* Cart & Tender Panel */}
          <div className="lg:col-span-5">
            <div className="fw-card sticky top-4 space-y-3 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-extrabold text-ink">
                  {isEn ? `Current Ticket (${cart.length})` : `الفاتورة الحالية (${cart.length})`}
                </h2>
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    disabled={cart.length === 0}
                    onClick={handleHoldCart}
                    className="rounded-lg border px-2.5 py-1 text-[11px] font-bold disabled:opacity-40"
                  >
                    {isEn ? "Hold" : "تعليق"}
                  </button>
                  <button
                    type="button"
                    disabled={cart.length === 0}
                    onClick={() => setCart([])}
                    className="rounded-lg border px-2.5 py-1 text-[11px] font-bold text-danger disabled:opacity-40"
                  >
                    {isEn ? "Clear" : "مسح"}
                  </button>
                </div>
              </div>

              <div className="max-h-64 space-y-2 overflow-y-auto">
                {cart.length === 0 ? (
                  <p className="py-6 text-center text-xs text-muted">
                    {isEn ? "Scan a barcode or tap a product to begin." : "امسح باركود أو اختر منتجًا لبدء الفاتورة."}
                  </p>
                ) : (
                  cart.map((c, idx) => (
                    <div key={c.item.store_offer_id} className="rounded-xl border bg-canvas/50 p-2.5 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-extrabold text-ink">
                          {isEn ? c.item.name_en || c.item.name_ar : c.item.name_ar}
                        </span>
                        <button
                          type="button"
                          onClick={() => setCart((p) => p.filter((_, i) => i !== idx))}
                          className="text-danger hover:underline"
                        >
                          ✕
                        </button>
                      </div>
                      <div className="mt-1.5 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() =>
                              setCart((p) =>
                                p.map((row, i) =>
                                  i === idx
                                    ? { ...row, qty: String(Math.max(0.05, Number((toNum(row.qty) - 1).toFixed(3)))) }
                                    : row,
                                ),
                              )
                            }
                            className="h-7 w-7 rounded-lg border bg-white font-bold"
                          >
                            -
                          </button>
                          <input
                            type="number"
                            step="0.05"
                            min="0.001"
                            value={c.qty}
                            onChange={(e) =>
                              setCart((p) => p.map((row, i) => (i === idx ? { ...row, qty: e.target.value } : row)))
                            }
                            className="h-7 w-16 rounded-lg border bg-white px-1.5 text-center font-bold"
                          />
                          <button
                            type="button"
                            onClick={() =>
                              setCart((p) =>
                                p.map((row, i) =>
                                  i === idx ? { ...row, qty: String(Number((toNum(row.qty) + 1).toFixed(3))) } : row,
                                ),
                              )
                            }
                            className="h-7 w-7 rounded-lg border bg-white font-bold"
                          >
                            +
                          </button>
                        </div>
                        <span className="font-extrabold text-brand">
                          {fmtMoney(toNum(c.qty) * toNum(c.item.price_egp) - toNum(c.item_discount_egp))}
                        </span>
                      </div>
                    </div>
                  ))
                )}
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs">
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Discount (EGP)" : "خصم الفاتورة (ج.م)"}</span>
                  <input
                    value={orderDiscount}
                    onChange={(e) => setOrderDiscount(e.target.value)}
                    className="min-h-9 w-full rounded-xl border px-2.5 font-bold"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Customer Phone/Email" : "هاتف/إيميل العميل (اختياري)"}</span>
                  <input
                    value={customerQuery}
                    onChange={(e) => setCustomerQuery(e.target.value)}
                    placeholder="010..."
                    className="min-h-9 w-full rounded-xl border px-2.5"
                  />
                </label>
              </div>

              <div className="grid grid-cols-5 gap-1 text-[11px]">
                {(
                  [
                    ["cash", isEn ? "Cash" : "كاش"],
                    ["card", isEn ? "Card" : "بطاقة"],
                    ["instapay", "InstaPay"],
                    ["wallet", isEn ? "Wallet" : "محفظة"],
                    ["split", isEn ? "Split" : "مختلط"],
                  ] as const
                ).map(([m, label]) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setPaymentMethod(m)}
                    className={`min-h-9 rounded-lg font-extrabold ${
                      paymentMethod === m ? "bg-brand text-white" : "border bg-canvas text-ink"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {paymentMethod === "cash" && (
                <div className="space-y-1.5 text-xs">
                  <div className="flex flex-wrap gap-1.5">
                    {[50, 100, 200, 500].map((v) => (
                      <button
                        key={v}
                        type="button"
                        onClick={() => setTenderedCash(String(v))}
                        className="rounded-lg border bg-canvas px-2.5 py-1 font-bold hover:bg-brand-soft"
                      >
                        {v}
                      </button>
                    ))}
                    <button
                      type="button"
                      onClick={() => setTenderedCash(fmtMoney(totals.net))}
                      className="rounded-lg border bg-safe-soft px-2.5 py-1 font-bold text-safe"
                    >
                      {isEn ? "Exact" : "المبلغ بالضبط"}
                    </button>
                  </div>
                  <input
                    value={tenderedCash}
                    onChange={(e) => setTenderedCash(e.target.value)}
                    placeholder={isEn ? "Cash received…" : "المدفوع نقدًا…"}
                    className="min-h-9 w-full rounded-xl border px-3 font-extrabold"
                  />
                </div>
              )}

              {paymentMethod === "split" && (
                <div className="grid grid-cols-3 gap-1.5 text-xs">
                  <label className="space-y-0.5">
                    <span className="font-bold text-muted">{isEn ? "Cash" : "كاش"}</span>
                    <input value={splitCash} onChange={(e) => setSplitCash(e.target.value)} className="min-h-9 w-full rounded-lg border px-2 font-bold" />
                  </label>
                  <label className="space-y-0.5">
                    <span className="font-bold text-muted">{isEn ? "Card" : "بطاقة"}</span>
                    <input value={splitCard} onChange={(e) => setSplitCard(e.target.value)} className="min-h-9 w-full rounded-lg border px-2 font-bold" />
                  </label>
                  <label className="space-y-0.5">
                    <span className="font-bold text-muted">InstaPay</span>
                    <input value={splitInsta} onChange={(e) => setSplitInsta(e.target.value)} className="min-h-9 w-full rounded-lg border px-2 font-bold" />
                  </label>
                </div>
              )}

              {(paymentMethod === "card" || paymentMethod === "instapay" || paymentMethod === "wallet") && (
                <input
                  value={payRef}
                  onChange={(e) => setPayRef(e.target.value)}
                  placeholder={isEn ? "Approval / transfer reference (optional)" : "رقم المرجع / التحويل (اختياري)"}
                  className="min-h-9 w-full rounded-xl border px-3 text-xs"
                />
              )}

              <div className="space-y-1 rounded-2xl bg-canvas p-3 text-xs">
                <div className="flex justify-between">
                  <span className="text-muted">{isEn ? "Gross" : "الإجمالي"}</span>
                  <span className="font-bold">{fmtMoney(totals.gross)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted">{isEn ? "Discount" : "الخصم"}</span>
                  <span className="font-bold text-safe">-{fmtMoney(totals.disc)}</span>
                </div>
                <div className="flex justify-between border-t pt-1.5 text-base font-extrabold text-ink">
                  <span>{isEn ? "Net Due" : "الصافي"}</span>
                  <span className="text-brand">{fmtMoney(totals.net)} {isEn ? "EGP" : "ج.م"}</span>
                </div>
                {(paymentMethod === "cash" || paymentMethod === "split") && totals.change > 0 && (
                  <div className="flex justify-between text-sm font-extrabold text-safe">
                    <span>{isEn ? "Change Due" : "الباقي للعميل"}</span>
                    <span>{fmtMoney(totals.change)} {isEn ? "EGP" : "ج.م"}</span>
                  </div>
                )}
              </div>

              <button
                type="button"
                disabled={busy || cart.length === 0}
                onClick={() => void handleCheckout()}
                className="min-h-12 w-full rounded-2xl bg-safe text-sm font-extrabold text-white shadow-sm hover:opacity-95 disabled:opacity-45"
              >
                {busy
                  ? "…"
                  : isEn
                    ? `Complete Sale · ${fmtMoney(totals.net)} EGP`
                    : `إتمام البيع · ${fmtMoney(totals.net)} ج.م`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Sales & Returns View */}
      {activeShift && view === "sales" && (
        <div className="no-print fw-card space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <input
              value={salesQuery}
              onChange={(e) => setSalesQuery(e.target.value)}
              placeholder={isEn ? "Search receipt # or phone…" : "ابحث برقم الإيصال أو الهاتف…"}
              className="min-h-10 w-64 rounded-xl border px-3 text-xs"
            />
            <button
              type="button"
              onClick={() =>
                downloadExcelCsv(
                  "pos-sales.csv",
                  ["Receipt", "Date", "Payment", "Status", "Net EGP"],
                  recentSales.map((s) => [s.receipt_number, s.created_at, s.payment_method, s.status, s.net_sales_egp]),
                )
              }
              className="min-h-9 rounded-xl border px-3 text-xs font-bold"
            >
              {isEn ? "Export CSV" : "تصدير CSV"}
            </button>
          </div>
          <div className="space-y-2.5">
            {recentSales.map((s) => (
              <div key={s.id} className="rounded-2xl border p-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-extrabold text-ink">{s.receipt_number}</span>
                    <span className="mx-2 text-muted">{new Date(s.created_at).toLocaleString(isEn ? "en-GB" : "ar-EG")}</span>
                    <span className="rounded-full bg-canvas px-2 py-0.5 text-[10px] font-bold">{s.payment_method}</span>
                    <span className="mx-1 rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-bold text-brand">{s.status}</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-extrabold text-safe">{s.net_sales_egp} {isEn ? "EGP" : "ج.م"}</span>
                    <button
                      type="button"
                      onClick={() => setReceiptSale(s)}
                      className="rounded-lg border px-2.5 py-1 font-bold"
                    >
                      {isEn ? "Print" : "طباعة"}
                    </button>
                  </div>
                </div>
                <div className="mt-2 space-y-1 border-t pt-2">
                  {s.items.map((it) => {
                    const rem = Math.max(0, toNum(it.qty) - toNum(it.returned_qty));
                    return (
                      <div key={it.id} className="flex items-center justify-between gap-2">
                        <span>
                          {isEn ? it.product_name_en || it.product_name_ar : it.product_name_ar} × {it.qty}
                          {toNum(it.returned_qty) > 0 && (
                            <span className="ms-1 text-danger">({isEn ? "ret:" : "مرتجع:"} {it.returned_qty})</span>
                          )}
                        </span>
                        {rem > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              setReturnTarget({ sale: s, item: it });
                              setReturnQty(String(rem));
                            }}
                            className="rounded-lg bg-danger-soft px-2 py-0.5 text-[10px] font-extrabold text-danger"
                          >
                            {isEn ? "Return" : "مرتجع"}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Shifts / Z-Report View */}
      {activeShift && view === "shifts" && (
        <div className="no-print fw-card space-y-3 p-4">
          <div className="flex justify-end">
            <button
              type="button"
              onClick={() =>
                downloadExcelCsv(
                  "pos-shifts.csv",
                  ["Opened", "Cashier", "Status", "Opening", "Cash Sales", "Expected", "Counted", "Variance"],
                  shifts.map((sh) => [
                    sh.opened_at,
                    sh.cashier_name,
                    sh.status,
                    sh.opening_float_egp,
                    sh.cash_sales_egp,
                    sh.expected_cash_egp ?? "",
                    sh.counted_cash_egp ?? "",
                    sh.variance_egp ?? "",
                  ]),
                )
              }
              className="min-h-9 rounded-xl border px-3 text-xs font-bold"
            >
              {isEn ? "Export Shifts CSV" : "تصدير الورديات CSV"}
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-start text-xs">
              <thead>
                <tr className="border-b text-muted">
                  <th className="p-2 text-start">{isEn ? "Opened" : "الفتح"}</th>
                  <th className="p-2 text-start">{isEn ? "Cashier" : "الكاشير"}</th>
                  <th className="p-2 text-start">{isEn ? "Status" : "الحالة"}</th>
                  <th className="p-2 text-start">{isEn ? "Sales" : "فواتير"}</th>
                  <th className="p-2 text-start">{isEn ? "Expected" : "المتوقع"}</th>
                  <th className="p-2 text-start">{isEn ? "Counted" : "الفعلي"}</th>
                  <th className="p-2 text-start">{isEn ? "Variance" : "الفرق"}</th>
                </tr>
              </thead>
              <tbody>
                {shifts.map((sh) => (
                  <tr key={sh.id} className="border-b">
                    <td className="p-2">{new Date(sh.opened_at).toLocaleString(isEn ? "en-GB" : "ar-EG")}</td>
                    <td className="p-2 font-bold">{sh.cashier_name || "—"}</td>
                    <td className="p-2">{sh.status}</td>
                    <td className="p-2">{sh.sales_count}</td>
                    <td className="p-2 font-bold">{sh.expected_cash_egp ?? "—"}</td>
                    <td className="p-2 font-bold">{sh.counted_cash_egp ?? "—"}</td>
                    <td className={`p-2 font-extrabold ${toNum(sh.variance_egp ?? "0") !== 0 && Number(sh.variance_egp ?? 0) < 0 ? "text-danger" : "text-safe"}`}>
                      {sh.variance_egp ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 80mm Thermal Receipt Modal */}
      {receiptSale && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 print:static print:bg-transparent print:p-0">
          <div className="print-receipt w-full max-w-xs rounded-2xl bg-white p-5 font-mono text-xs text-ink shadow-xl">
            <div className="border-b border-dashed pb-2 text-center">
              <div className="text-sm font-extrabold">{storeName}</div>
              <div className="mt-0.5 text-[10px]">{receiptSale.receipt_number}</div>
              <div className="text-[10px]">{new Date(receiptSale.created_at).toLocaleString("en-GB")}</div>
            </div>
            <div className="space-y-1 border-b border-dashed py-2">
              {receiptSale.items.map((it) => (
                <div key={it.id} className="flex justify-between gap-2">
                  <span>
                    {it.qty}× {it.product_name_ar}
                  </span>
                  <span className="font-bold">{it.line_total_egp}</span>
                </div>
              ))}
            </div>
            <div className="space-y-0.5 py-2">
              <div className="flex justify-between">
                <span>{isEn ? "Gross" : "الإجمالي"}</span>
                <span>{receiptSale.gross_sales_egp}</span>
              </div>
              <div className="flex justify-between">
                <span>{isEn ? "Discount" : "الخصم"}</span>
                <span>-{receiptSale.discount_egp}</span>
              </div>
              <div className="flex justify-between text-sm font-extrabold">
                <span>{isEn ? "TOTAL" : "الصافي"}</span>
                <span>{receiptSale.net_sales_egp} EGP</span>
              </div>
              <div className="flex justify-between text-[10px]">
                <span>{receiptSale.payment_method.toUpperCase()}</span>
                <span>{isEn ? "Change:" : "الباقي:"} {receiptSale.change_due_egp}</span>
              </div>
            </div>
            <div className="no-print mt-3 flex gap-2">
              <button
                type="button"
                onClick={() => window.print()}
                className="min-h-10 flex-1 rounded-xl bg-brand font-sans text-xs font-extrabold text-white"
              >
                {isEn ? "Print 80mm" : "طباعة 80mm"}
              </button>
              <button
                type="button"
                onClick={() => setReceiptSale(null)}
                className="min-h-10 flex-1 rounded-xl border font-sans text-xs font-bold"
              >
                {isEn ? "Done" : "إغلاق"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Drawer Movement Modal */}
      {showMoveModal && (
        <div className="no-print fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
          <form onSubmit={(e) => void handleCashMovement(e)} className="w-full max-w-sm space-y-3 rounded-2xl bg-white p-5 shadow-xl">
            <h3 className="text-sm font-extrabold">{isEn ? "Cash Drawer Movement" : "تسجيل حركة درج الكاشير"}</h3>
            <div className="grid grid-cols-2 gap-2 text-xs">
              <button type="button" onClick={() => setMoveDraft((p) => ({ ...p, type: "paid_in" }))} className={`min-h-9 rounded-xl font-bold ${moveDraft.type === "paid_in" ? "bg-safe text-white" : "border"}`}>
                {isEn ? "Paid In" : "إيداع بالدرج"}
              </button>
              <button type="button" onClick={() => setMoveDraft((p) => ({ ...p, type: "paid_out" }))} className={`min-h-9 rounded-xl font-bold ${moveDraft.type === "paid_out" ? "bg-danger text-white" : "border"}`}>
                {isEn ? "Paid Out" : "صرف من الدرج"}
              </button>
            </div>
            <input value={moveDraft.amount} onChange={(e) => setMoveDraft((p) => ({ ...p, amount: e.target.value }))} placeholder={isEn ? "Amount (EGP)" : "المبلغ (ج.م)"} required className="min-h-10 w-full rounded-xl border px-3 text-xs font-bold" />
            <input value={moveDraft.reason} onChange={(e) => setMoveDraft((p) => ({ ...p, reason: e.target.value }))} placeholder={isEn ? "Reason" : "السبب"} required className="min-h-10 w-full rounded-xl border px-3 text-xs" />
            <div className="flex gap-2">
              <button type="submit" disabled={busy} className="min-h-10 flex-1 rounded-xl bg-brand text-xs font-extrabold text-white">{isEn ? "Save" : "حفظ"}</button>
              <button type="button" onClick={() => setShowMoveModal(false)} className="min-h-10 flex-1 rounded-xl border text-xs font-bold">{isEn ? "Cancel" : "إلغاء"}</button>
            </div>
          </form>
        </div>
      )}

      {/* Close Shift Modal */}
      {showCloseModal && activeShift && (
        <div className="no-print fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
          <form onSubmit={(e) => void handleCloseShift(e)} className="w-full max-w-sm space-y-3 rounded-2xl bg-white p-5 shadow-xl">
            <h3 className="text-sm font-extrabold">{isEn ? "Close Shift (Z-Report)" : "تقفيل الوردية (Z-Report)"}</h3>
            {activeShift.expected_cash_egp !== null ? (
              <div className="rounded-xl bg-canvas p-3 text-xs">
                <div className="flex justify-between">
                  <span>{isEn ? "Expected Cash:" : "النقدية المتوقعة:"}</span>
                  <span className="font-extrabold">{activeShift.expected_cash_egp}</span>
                </div>
              </div>
            ) : (
              <div className="rounded-xl bg-brand-soft/60 p-3 text-[11px] font-bold text-brand">
                {isEn
                  ? "Blind Cash Drop: enter actual counted drawer cash. Variance is logged automatically."
                  : "جرد أعمى آمن: أدخل النقدية الفعلية بعد العد، وسيحسب النظام الفرق ويسجله في تقرير الإغلاق."}
              </div>
            )}
            <label className="block space-y-1 text-xs">
              <span className="font-bold text-muted">{isEn ? "Actual Counted Cash (EGP)" : "النقدية الفعلية بعد العد (ج.م)"}</span>
              <input value={countedCash} onChange={(e) => setCountedCash(e.target.value)} placeholder="0.00" required className="min-h-10 w-full rounded-xl border px-3 text-sm font-extrabold" />
            </label>
            <input value={closeNotes} onChange={(e) => setCloseNotes(e.target.value)} placeholder={isEn ? "Notes (optional)" : "ملاحظات (اختياري)"} className="min-h-10 w-full rounded-xl border px-3 text-xs" />
            <div className="flex gap-2">
              <button type="submit" disabled={busy} className="min-h-10 flex-1 rounded-xl bg-danger text-xs font-extrabold text-white">{isEn ? "Confirm Close" : "تأكيد التقفيل"}</button>
              <button type="button" onClick={() => setShowCloseModal(false)} className="min-h-10 flex-1 rounded-xl border text-xs font-bold">{isEn ? "Cancel" : "إلغاء"}</button>
            </div>
          </form>
        </div>
      )}

      {/* Return Modal */}
      {returnTarget && (
        <div className="no-print fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
          <form onSubmit={(e) => void handleReturnSubmit(e)} className="w-full max-w-sm space-y-3 rounded-2xl bg-white p-5 shadow-xl">
            <h3 className="text-sm font-extrabold">
              {isEn ? "Process POS Return" : "تسجيل مرتجع فاتورة"} — {returnTarget.sale.receipt_number}
            </h3>
            <p className="text-xs text-muted">{returnTarget.item.product_name_ar}</p>
            <div className="grid grid-cols-2 gap-2 text-xs">
              <label className="space-y-1">
                <span className="font-bold">{isEn ? "Qty" : "الكمية"}</span>
                <input value={returnQty} onChange={(e) => setReturnQty(e.target.value)} required className="min-h-9 w-full rounded-xl border px-2 font-bold" />
              </label>
              <label className="space-y-1">
                <span className="font-bold">{isEn ? "Refund Method" : "طريقة الرد"}</span>
                <select value={returnMethod} onChange={(e) => setReturnMethod(e.target.value as "cash" | "card" | "instapay" | "wallet")} className="min-h-9 w-full rounded-xl border px-2">
                  <option value="cash">{isEn ? "Cash" : "كاش"}</option>
                  <option value="card">{isEn ? "Card" : "بطاقة"}</option>
                  <option value="instapay">InstaPay</option>
                  <option value="wallet">{isEn ? "Wallet" : "محفظة"}</option>
                </select>
              </label>
            </div>
            <select value={returnDisp} onChange={(e) => setReturnDisp(e.target.value as "return_to_stock" | "return_to_waste")} className="min-h-9 w-full rounded-xl border px-2 text-xs font-bold">
              <option value="return_to_waste">{isEn ? "Perishable → Waste (Food Safety)" : "قابل للتلف → هالك (سلامة غذاء)"}</option>
              <option value="return_to_stock">{isEn ? "Sealed Dry Good → Return to Stock" : "جاف مغلق → إعادة للمخزون"}</option>
            </select>
            <input value={returnReason} onChange={(e) => setReturnReason(e.target.value)} placeholder={isEn ? "Reason (required)" : "سبب المرتجع (إلزامي)"} required className="min-h-10 w-full rounded-xl border px-3 text-xs" />
            <div className="flex gap-2">
              <button type="submit" disabled={busy} className="min-h-10 flex-1 rounded-xl bg-danger text-xs font-extrabold text-white">{isEn ? "Confirm Return" : "تأكيد المرتجع"}</button>
              <button type="button" onClick={() => setReturnTarget(null)} className="min-h-10 flex-1 rounded-xl border text-xs font-bold">{isEn ? "Cancel" : "إلغاء"}</button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
