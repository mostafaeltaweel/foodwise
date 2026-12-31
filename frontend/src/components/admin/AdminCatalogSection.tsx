import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type BulkImportResult,
  type CanonicalUnit,
  type Ingredient,
  type NearExpiryBatch,
  type PickerOrder,
  type RefundAdjustment,
  type RefundAdjustmentType,
  type SkuMarginHealth,
  type StaffPermissions,
  type StoreFeatureFlags,
  type WasteLog,
} from "../../lib/api";
import { downloadBulkProductTemplate, downloadExcelCsv } from "../../lib/csvExport";
import { uploadStoreMedia } from "../../lib/mediaUpload";
import { pickLocalized, type Lang } from "../../lib/i18n";
import { CloseIcon } from "../Icons";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  perms: StaffPermissions;
  featureFlags: StoreFeatureFlags;
  margins: SkuMarginHealth[];
  nearExpiry: NearExpiryBatch[];
  wasteLogs: WasteLog[];
  refunds: RefundAdjustment[];
  storeOrders: PickerOrder[];
  horizonDays: number;
  setHorizonDays: (d: number) => void;
  onRefresh: () => Promise<void>;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

const REFUND_TYPES: Array<{ value: RefundAdjustmentType; ar: string; en: string }> = [
  { value: "partial_refund", ar: "استرداد جزئي", en: "Partial refund" },
  { value: "full_cancel", ar: "إلغاء كامل", en: "Full cancel" },
  { value: "return_to_waste", ar: "مرتجع طازج (إلى الهالك)", en: "Return to waste (perishable)" },
  { value: "return_to_stock", ar: "مرتجع جاف سليم (للمخزون)", en: "Return to stock (sealed dry)" },
  { value: "price_adjustment", ar: "تسوية سعر", en: "Price adjustment" },
];

export function AdminCatalogSection({
  lang,
  token,
  storeId,
  perms,
  featureFlags,
  margins,
  nearExpiry,
  wasteLogs,
  refunds,
  storeOrders,
  horizonDays,
  setHorizonDays,
  onRefresh,
  onNotice,
}: Props) {
  const isEn = lang === "en";
  const [subView, setSubView] = useState<"catalog" | "recovery">("catalog");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [offerEdits, setOfferEdits] = useState<
    Record<string, { price_egp: string; cost_price_egp: string; markdown_pct: string }>
  >({});

  // Receive batch draft
  const [batchDraft, setBatchDraft] = useState({
    store_offer_id: "",
    lot_code: "",
    qty: "10",
    expires_at: "2027-06-30",
    unit_cost_egp: "",
  });

  // Refund draft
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

  // Product Create/Edit Modal
  const [modalMode, setModalMode] = useState<"closed" | "create" | "edit">("closed");
  const [editingOfferId, setEditingOfferId] = useState<string | null>(null);
  const [prodForm, setProdForm] = useState({
    name_ar: "",
    name_en: "",
    brand: "",
    category: "ألبان وأجبان",
    barcode: "",
    pack_size_value: "1",
    pack_size_unit: "pcs" as CanonicalUnit,
    is_perishable: false,
    image_url: "",
    primary_ingredient_id: "",
    price_egp: "",
    cost_price_egp: "",
    markdown_pct: "0.00",
    on_hand_qty: "10",
    initial_expires_at: "2027-06-30",
    initial_lot_code: "INIT-01",
    is_active: true,
  });
  const [uploading, setUploading] = useState(false);
  const [ingQuery, setIngQuery] = useState("");
  const [ingResults, setIngResults] = useState<Ingredient[]>([]);

  // Bulk Excel/CSV import modal state
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkFileName, setBulkFileName] = useState("");
  const [bulkBase64, setBulkBase64] = useState("");
  const [bulkResult, setBulkResult] = useState<BulkImportResult | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);

  const handleBulkFileChange = async (file: File | null) => {
    if (!file) return;
    setBulkBusy(true);
    setBulkResult(null);
    onNotice(null);
    try {
      const b64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Read error"));
        reader.readAsDataURL(file);
      });
      setBulkFileName(file.name);
      setBulkBase64(b64);
      const preview = await api.bulkImportAdminProducts(
        storeId,
        { filename: file.name, content_base64: b64, dry_run: true },
        token,
      );
      setBulkResult(preview);
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Failed to parse file" });
    } finally {
      setBulkBusy(false);
    }
  };

  const handleApplyBulkImport = async () => {
    if (!bulkFileName || !bulkBase64) return;
    setBulkBusy(true);
    try {
      const applied = await api.bulkImportAdminProducts(
        storeId,
        { filename: bulkFileName, content_base64: bulkBase64, dry_run: false },
        token,
      );
      setBulkResult(applied);
      onNotice({
        tone: "ok",
        text: isEn
          ? `Imported ${applied.applied_created} new & updated ${applied.applied_updated} products!`
          : `تم استيراد ${applied.applied_created} منتج جديد وتحديث ${applied.applied_updated} منتج بنجاح!`,
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Import failed" });
    } finally {
      setBulkBusy(false);
    }
  };

  const exportCatalogCsv = () => {
    downloadExcelCsv(
      "foodwise-catalog.csv",
      ["Name AR", "Name EN", "Category", "Barcode", "Price EGP", "Cost EGP", "Discount %", "Gross Margin %", "Sellable Qty", "Image URL"],
      margins.map((r) => [
        r.name_ar, r.name_en ?? "", r.category ?? "", r.barcode ?? "",
        r.price_egp, r.cost_price_egp, r.markdown_pct, r.gross_margin_pct ?? "",
        r.sellable_qty, r.image_url ?? "",
      ]),
    );
  };

  useEffect(() => {
    setOfferEdits(
      Object.fromEntries(
        margins.map((r) => [
          r.store_offer_id,
          { price_egp: r.price_egp, cost_price_egp: r.cost_price_egp, markdown_pct: r.markdown_pct },
        ]),
      ),
    );
    if (margins[0] && !batchDraft.store_offer_id) {
      setBatchDraft((prev) => ({
        ...prev,
        store_offer_id: margins[0].store_offer_id,
        unit_cost_egp: margins[0].cost_price_egp,
      }));
    }
  }, [batchDraft.store_offer_id, margins]);

  useEffect(() => {
    if (modalMode === "closed" || ingQuery.trim().length < 2) {
      setIngResults([]);
      return;
    }
    const timer = window.setTimeout(() => {
      void api
        .ingredients(ingQuery.trim(), 8)
        .then((res) => setIngResults(res.slice(0, 8)))
        .catch(() => setIngResults([]));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [ingQuery, modalMode]);

  const openCreateModal = () => {
    setEditingOfferId(null);
    setIngQuery("");
    setProdForm({
      name_ar: "",
      name_en: "",
      brand: "",
      category: "بقالة",
      barcode: "",
      pack_size_value: "1",
      pack_size_unit: "pcs",
      is_perishable: false,
      image_url: "",
      primary_ingredient_id: "",
      price_egp: "",
      cost_price_egp: "",
      markdown_pct: "0.00",
      on_hand_qty: "10",
      initial_expires_at: "2027-06-30",
      initial_lot_code: "INIT-01",
      is_active: true,
    });
    setModalMode("create");
  };

  const openEditModal = (row: SkuMarginHealth) => {
    setEditingOfferId(row.store_offer_id);
    setIngQuery(row.primary_ingredient_name_ar ?? "");
    setProdForm({
      name_ar: row.name_ar,
      name_en: row.name_en ?? "",
      brand: row.brand ?? "",
      category: row.category ?? "",
      barcode: row.barcode ?? "",
      pack_size_value: row.pack_size_value ?? "1",
      pack_size_unit: row.pack_size_unit ?? "pcs",
      is_perishable: Boolean(row.is_perishable),
      image_url: row.image_url ?? "",
      primary_ingredient_id: row.primary_ingredient_id ?? "",
      price_egp: row.price_egp,
      cost_price_egp: row.cost_price_egp,
      markdown_pct: row.markdown_pct,
      on_hand_qty: String(row.on_hand_qty),
      initial_expires_at: "2027-06-30",
      initial_lot_code: "INIT-01",
      is_active: row.is_active,
    });
    setModalMode("edit");
  };

  const handleImagePick = async (file: File | null) => {
    if (!file) return;
    setUploading(true);
    onNotice(null);
    try {
      const publicUrl = await uploadStoreMedia(storeId, file);
      setProdForm((p) => ({ ...p, image_url: publicUrl }));
      onNotice({ tone: "ok", text: isEn ? "Image uploaded." : "تم رفع الصورة بنجاح." });
    } catch (err) {
      onNotice({
        tone: "danger",
        text: err instanceof Error ? err.message : isEn ? "Upload failed" : "فشل رفع الصورة",
      });
    } finally {
      setUploading(false);
    }
  };

  const handleSaveProductModal = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("modal-save");
    onNotice(null);
    try {
      if (modalMode === "create") {
        await api.createAdminProduct(
          storeId,
          {
            name_ar: prodForm.name_ar.trim(),
            name_en: prodForm.name_en.trim() || null,
            brand: prodForm.brand.trim() || null,
            category: prodForm.category.trim() || null,
            barcode: prodForm.barcode.trim() || null,
            pack_size_value: prodForm.pack_size_value || "1",
            pack_size_unit: prodForm.pack_size_unit,
            is_perishable: prodForm.is_perishable,
            image_url: prodForm.image_url.trim() || null,
            primary_ingredient_id: prodForm.primary_ingredient_id || null,
            price_egp: prodForm.price_egp,
            cost_price_egp: prodForm.cost_price_egp,
            markdown_pct: prodForm.markdown_pct || "0.00",
            initial_qty: Math.max(0, Number(prodForm.on_hand_qty) || 0),
            initial_expires_at: prodForm.initial_expires_at || null,
            initial_lot_code: prodForm.initial_lot_code || null,
            is_active: prodForm.is_active,
          },
          token,
        );
        onNotice({
          tone: "ok",
          text: isEn ? "New product added to store." : "تمت إضافة المنتج الجديد للمتجر بنجاح.",
        });
      } else if (editingOfferId) {
        await api.updateAdminOfferCatalog(
          storeId,
          editingOfferId,
          {
            name_ar: prodForm.name_ar.trim(),
            name_en: prodForm.name_en.trim() || null,
            brand: prodForm.brand.trim() || null,
            category: prodForm.category.trim() || null,
            barcode: prodForm.barcode.trim() || null,
            pack_size_value: prodForm.pack_size_value || "1",
            pack_size_unit: prodForm.pack_size_unit,
            is_perishable: prodForm.is_perishable,
            image_url: prodForm.image_url.trim() || null,
            primary_ingredient_id: prodForm.primary_ingredient_id || null,
            price_egp: prodForm.price_egp,
            cost_price_egp: prodForm.cost_price_egp,
            markdown_pct: prodForm.markdown_pct || "0.00",
            on_hand_qty: Math.max(0, Number(prodForm.on_hand_qty) || 0),
            is_active: prodForm.is_active,
          },
          token,
        );
        onNotice({
          tone: "ok",
          text: isEn ? "Product & stock updated." : "تم تحديث بيانات المنتج والمخزون بنجاح.",
        });
      }
      setModalMode("closed");
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleSaveOffer = async (offerId: string) => {
    const draft = offerEdits[offerId];
    if (!draft) return;
    setBusy(`offer-${offerId}`);
    try {
      await api.updateAdminOffer(storeId, offerId, draft, token);
      onNotice({ tone: "ok", text: isEn ? "Pricing saved." : "تم تحديث السعر والتكلفة والخصم." });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleQuickMarkdown = async (offerId: string, pct: string) => {
    setBusy(`md-${offerId}`);
    try {
      await api.updateAdminOffer(storeId, offerId, { markdown_pct: pct }, token);
      onNotice({
        tone: "ok",
        text: isEn ? `Applied -${pct}% markdown.` : `تم تطبيق خصم -${pct}% بنجاح.`,
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleReceiveBatch = async (e: FormEvent) => {
    e.preventDefault();
    if (!batchDraft.store_offer_id) return;
    setBusy("receive-batch");
    try {
      await api.receiveAdminBatch(
        storeId,
        {
          store_offer_id: batchDraft.store_offer_id,
          lot_code: batchDraft.lot_code.trim() || null,
          qty: Number(batchDraft.qty),
          expires_at: batchDraft.expires_at,
          unit_cost_egp: batchDraft.unit_cost_egp,
        },
        token,
      );
      onNotice({ tone: "ok", text: isEn ? "New batch received." : "تم استلام الدفعة وإضافتها للمخزون." });
      setBatchDraft((prev) => ({ ...prev, lot_code: "" }));
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleRecordRefund = async (e: FormEvent) => {
    e.preventDefault();
    if (!refundDraft.order_id) return;
    setBusy("refund");
    try {
      await api.recordAdminRefund(
        storeId,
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
      onNotice({
        tone: "ok",
        text: isEn ? "Refund entry appended." : "تم تسجيل القيد في دفتر التسويات.",
      });
      setRefundDraft((prev) => ({ ...prev, reason: "", sales_adjustment_egp: "0.00" }));
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const filteredMargins = margins.filter((r) => {
    if (!search.trim()) return true;
    const q = search.trim().toLowerCase();
    return (
      r.name_ar.toLowerCase().includes(q) ||
      (r.name_en ?? "").toLowerCase().includes(q) ||
      (r.barcode ?? "").includes(q) ||
      (r.category ?? "").toLowerCase().includes(q)
    );
  });

  const selectedRefundOrder = storeOrders.find((o) => o.id === refundDraft.order_id) ?? null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1.5 rounded-xl border bg-white p-1">
          <button
            type="button"
            onClick={() => setSubView("catalog")}
            className={`min-h-9 rounded-lg px-3.5 text-xs font-extrabold ${
              subView === "catalog" ? "bg-brand text-white" : "text-muted hover:text-ink"
            }`}
          >
            {isEn ? `Products & Stock (${margins.length})` : `المنتجات والمخزون (${margins.length})`}
          </button>
          <button
            type="button"
            onClick={() => setSubView("recovery")}
            className={`min-h-9 rounded-lg px-3.5 text-xs font-extrabold ${
              subView === "recovery" ? "bg-brand text-white" : "text-muted hover:text-ink"
            }`}
          >
            {isEn ? "Near-Expiry, Waste & Refunds" : "قرب الانتهاء والهالك والمرتجعات"}
          </button>
        </div>
        {subView === "catalog" && (
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={exportCatalogCsv}
              className="min-h-10 rounded-xl border bg-white px-3.5 text-xs font-bold text-ink hover:bg-canvas"
            >
              {isEn ? "Export CSV" : "تصدير الكتالوج"}
            </button>
            {perms.can_edit_prices && (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setBulkResult(null);
                    setBulkFileName("");
                    setBulkBase64("");
                    setBulkOpen(true);
                  }}
                  className="min-h-10 rounded-xl border border-brand/35 bg-brand-soft px-3.5 text-xs font-extrabold text-brand hover:bg-brand hover:text-white"
                >
                  {isEn ? "Import Excel / CSV" : "استيراد Excel / CSV"}
                </button>
                <button
                  type="button"
                  onClick={openCreateModal}
                  className="min-h-10 rounded-xl bg-brand px-4 text-xs font-extrabold text-white shadow-xs hover:bg-brand-hover"
                >
                  {isEn ? "+ Add New Product" : "+ إضافة منتج جديد"}
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {subView === "catalog" && (
        <>
          {!featureFlags.enable_fefo_batches && (
            <div className="rounded-2xl border border-brand/30 bg-brand-soft/60 px-4 py-2.5 text-xs font-semibold text-brand">
              {isEn
                ? "Simple Stock Mode is active (FEFO batch tracking is OFF in Settings). Edit quantities directly on each product."
                : "وضع المخزون البسيط مُفعّل (تتبع دفعات FEFO متوقف من الإعدادات). يمكنك تعديل الكمية المتاحة مباشرة داخل زر «تعديل» لكل منتج."}
            </div>
          )}

          {perms.can_edit_prices && margins.length > 0 && featureFlags.enable_fefo_batches && (
            <form onSubmit={(e) => void handleReceiveBatch(e)} className="fw-card space-y-3 p-4 sm:p-5">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? "Receive New Inventory Batch (FEFO)" : "استلام دفعة مخزون جديدة (FEFO)"}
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

          <section className="fw-card space-y-3 p-4 sm:p-5">
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={isEn ? "Search by name, barcode, category..." : "ابحث باسم المنتج أو الباركود أو التصنيف..."}
              className="min-h-10 w-full rounded-xl border px-3 text-xs focus:border-brand focus:outline-none sm:max-w-sm"
            />
            <div className="overflow-x-auto">
              <table className="w-full min-w-[820px] text-xs">
                <thead>
                  <tr className="border-b text-muted">
                    <th className="py-2 text-start">{isEn ? "Product" : "المنتج"}</th>
                    <th className="py-2 text-start">{isEn ? "Price" : "السعر"}</th>
                    <th className="py-2 text-start">{isEn ? "Cost" : "التكلفة"}</th>
                    <th className="py-2 text-start">{isEn ? "Discount %" : "خصم %"}</th>
                    <th className="py-2 text-start">{isEn ? "Gross Margin" : "هامش الربح"}</th>
                    <th className="py-2 text-start">{isEn ? "Stock" : "المتاح"}</th>
                    <th className="py-2 text-start">{isEn ? "Actions" : "إجراءات"}</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {filteredMargins.map((row) => {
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
                      <tr key={row.store_offer_id} className={!row.is_active ? "opacity-55" : ""}>
                        <td className="py-2.5">
                          <div className="flex items-center gap-2.5">
                            {row.image_url ? (
                              <img
                                src={row.image_url}
                                alt={row.name_ar}
                                className="h-9 w-9 shrink-0 rounded-lg border object-cover"
                              />
                            ) : (
                              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-canvas text-[10px] font-bold text-muted">
                                IMG
                              </div>
                            )}
                            <div>
                              <div className="font-bold text-ink">
                                {pickLocalized(lang, row.name_ar, row.name_en)}
                              </div>
                              <div className="text-[10px] text-muted">
                                {row.category || "—"} {row.barcode ? `· ${row.barcode}` : ""}
                                {!row.is_active ? (isEn ? " · Hidden" : " · مخفي") : ""}
                              </div>
                            </div>
                          </div>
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
                          <span className={`rounded-full px-2.5 py-0.5 font-extrabold ${badgeCls}`}>
                            {row.gross_margin_pct ?? "—"}%
                          </span>
                        </td>
                        <td className="py-2 font-bold">
                          {row.sellable_qty}{" "}
                          <span className="text-[10px] font-normal text-muted">
                            ({row.on_hand_qty})
                          </span>
                        </td>
                        <td className="py-2">
                          {perms.can_edit_prices && (
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                disabled={busy === `offer-${row.store_offer_id}`}
                                onClick={() => void handleSaveOffer(row.store_offer_id)}
                                className="min-h-8 rounded-lg bg-ink px-2.5 text-[11px] font-bold text-white"
                              >
                                {isEn ? "Save" : "حفظ"}
                              </button>
                              <button
                                type="button"
                                onClick={() => openEditModal(row)}
                                className="min-h-8 rounded-lg border px-2.5 text-[11px] font-bold text-ink hover:bg-canvas"
                              >
                                {isEn ? "Edit" : "تعديل"}
                              </button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {subView === "recovery" && (
        <div className="space-y-5">
          <section className="fw-card space-y-3 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? "Near-Expiry Action Center" : "مركز إنقاذ قرب الانتهاء"}
              </h3>
              <select
                value={horizonDays}
                onChange={(e) => setHorizonDays(Number(e.target.value))}
                className="min-h-9 rounded-lg border bg-white px-2 text-xs font-bold"
              >
                <option value={7}>{isEn ? "Next 7 days" : "خلال 7 أيام"}</option>
                <option value={14}>{isEn ? "Next 14 days" : "خلال 14 يوم"}</option>
                <option value={30}>{isEn ? "Next 30 days" : "خلال 30 يوم"}</option>
                <option value={90}>{isEn ? "Next 90 days" : "خلال 90 يوم"}</option>
              </select>
            </div>
            {nearExpiry.length === 0 ? (
              <p className="text-xs text-muted">
                {isEn ? "No batches expiring in this window." : "لا توجد دفعات قريبة الانتهاء ضمن هذه المدة."}
              </p>
            ) : (
              <div className="space-y-2">
                {nearExpiry.map((b) => (
                  <div
                    key={b.batch_id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-canvas/40 px-3 py-2.5 text-xs"
                  >
                    <div>
                      <span className="font-bold text-ink">
                        {pickLocalized(lang, b.name_ar, b.name_en)}
                      </span>{" "}
                      <span className="text-muted">
                        · {b.on_hand_qty} · {b.expires_at} ({b.days_until_expiry}d) · {b.at_risk_cost_egp} EGP
                      </span>
                    </div>
                    {perms.can_edit_prices && (
                      <div className="flex gap-1.5">
                        {["20.00", "35.00"].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            disabled={busy === `md-${b.store_offer_id}`}
                            onClick={() => void handleQuickMarkdown(b.store_offer_id, pct)}
                            className="rounded-lg bg-brand-soft px-2.5 py-1 text-[11px] font-bold text-brand"
                          >
                            -{pct.replace(".00", "")}%
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          <form onSubmit={(e) => void handleRecordRefund(e)} className="fw-card space-y-3 p-5">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Append-Only Refund & Return Ledger" : "تسجيل مرتجع / استرداد (بدون ازدواج هالك)"}
            </h3>
            <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-4">
              <select
                required
                value={refundDraft.order_id}
                onChange={(e) => setRefundDraft((p) => ({ ...p, order_id: e.target.value, order_item_id: "" }))}
                className="min-h-10 rounded-xl border bg-white px-2"
              >
                <option value="">{isEn ? "Select Order" : "اختر الطلب"}</option>
                {storeOrders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_number} ({o.status})
                  </option>
                ))}
              </select>
              <select
                value={refundDraft.order_item_id}
                onChange={(e) => setRefundDraft((p) => ({ ...p, order_item_id: e.target.value }))}
                className="min-h-10 rounded-xl border bg-white px-2"
              >
                <option value="">{isEn ? "Item (for returns)" : "الصنف (للمرتجعات)"}</option>
                {(selectedRefundOrder?.items ?? []).map((it) => (
                  <option key={it.id} value={it.id}>
                    {pickLocalized(lang, it.name_ar, it.name_en)} (x{it.qty})
                  </option>
                ))}
              </select>
              <select
                value={refundDraft.adjustment_type}
                onChange={(e) =>
                  setRefundDraft((p) => ({ ...p, adjustment_type: e.target.value as RefundAdjustmentType }))
                }
                className="min-h-10 rounded-xl border bg-white px-2"
              >
                {REFUND_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>
                    {isEn ? t.en : t.ar}
                  </option>
                ))}
              </select>
              <input
                value={refundDraft.sales_adjustment_egp}
                onChange={(e) => setRefundDraft((p) => ({ ...p, sales_adjustment_egp: e.target.value }))}
                placeholder={isEn ? "Sales refund EGP" : "مبلغ الاسترداد ج.م"}
                className="min-h-10 rounded-xl border px-3"
              />
            </div>
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <input
                type="number"
                min={0}
                value={refundDraft.qty}
                onChange={(e) => setRefundDraft((p) => ({ ...p, qty: e.target.value }))}
                placeholder={isEn ? "Qty" : "الكمية"}
                className="min-h-10 w-24 rounded-xl border px-3"
              />
              <label className="flex items-center gap-1.5 font-semibold">
                <input
                  type="checkbox"
                  checked={refundDraft.is_perishable}
                  onChange={(e) => setRefundDraft((p) => ({ ...p, is_perishable: e.target.checked }))}
                />
                {isEn ? "Perishable" : "طازج / سريع التلف"}
              </label>
              <label className="flex items-center gap-1.5 font-semibold">
                <input
                  type="checkbox"
                  checked={refundDraft.inspection_passed}
                  onChange={(e) => setRefundDraft((p) => ({ ...p, inspection_passed: e.target.checked }))}
                />
                {isEn ? "Sealed dry inspection passed" : "اجتاز فحص السلامة"}
              </label>
              <input
                required
                value={refundDraft.reason}
                onChange={(e) => setRefundDraft((p) => ({ ...p, reason: e.target.value }))}
                placeholder={isEn ? "Reason (required)" : "السبب (إلزامي)"}
                className="min-h-10 flex-1 rounded-xl border px-3"
              />
              <button
                type="submit"
                disabled={busy === "refund"}
                className="min-h-10 rounded-xl bg-danger px-4 font-bold text-white"
              >
                {isEn ? "Record Entry" : "تسجيل القيد"}
              </button>
            </div>
          </form>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <section className="fw-card space-y-2 p-5 text-xs">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? `Waste Logs (${wasteLogs.length})` : `سجل الهالك (${wasteLogs.length})`}
              </h3>
              {wasteLogs.slice(0, 15).map((w) => (
                <div key={w.id} className="flex justify-between border-b py-1.5">
                  <span>{w.product_name_ar} · {w.reason} (x{w.qty})</span>
                  <strong className="text-danger">{w.total_cost_egp} EGP</strong>
                </div>
              ))}
            </section>
            <section className="fw-card space-y-2 p-5 text-xs">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? `Refunds (${refunds.length})` : `قيود التسويات (${refunds.length})`}
              </h3>
              {refunds.slice(0, 15).map((r) => (
                <div key={r.id} className="flex justify-between border-b py-1.5">
                  <span>{r.order_number} · {r.adjustment_type}</span>
                  <strong className="text-brand">-{r.sales_adjustment_egp} EGP</strong>
                </div>
              ))}
            </section>
          </div>
        </div>
      )}

      {/* Bulk Excel/CSV Import Modal */}
      {bulkOpen && (
        <div
          className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 p-0 backdrop-blur-xs sm:items-center sm:p-4"
          onClick={() => setBulkOpen(false)}
        >
          <div
            className="max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-t-3xl bg-white p-5 shadow-xl sm:rounded-3xl sm:p-6"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-4 flex items-center justify-between">
              <div>
                <h3 className="text-lg font-extrabold text-ink">
                  {isEn ? "Bulk Import Products (Excel .xlsx / CSV)" : "استيراد المنتجات بشيت Excel / CSV"}
                </h3>
                <p className="text-xs text-muted">
                  {isEn
                    ? "Preview rows & image URLs before saving to your store."
                    : "معاينة كاملة للصفوف وروابط الصور والأخطاء قبل الحفظ الفعلي."}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setBulkOpen(false)}
                className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted"
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </div>

            <div className="mb-4 flex flex-wrap items-center gap-3 rounded-2xl border bg-canvas/45 p-4 text-xs">
              <button
                type="button"
                onClick={downloadBulkProductTemplate}
                className="min-h-9 rounded-xl border border-brand/35 bg-white px-4 font-bold text-brand hover:bg-brand-soft"
              >
                {isEn ? "Download Template" : "تحميل قالب جاهز"}
              </button>
              <input
                type="file"
                accept=".xlsx,.csv"
                disabled={bulkBusy}
                onChange={(e) => void handleBulkFileChange(e.target.files?.[0] ?? null)}
              />
              {bulkBusy && <span className="font-bold text-brand">جاري المعالجة…</span>}
            </div>

            {bulkResult && (
              <div className="space-y-3 text-xs">
                <div className="flex flex-wrap gap-2">
                  <span className="rounded-full bg-canvas px-3 py-1 font-bold">
                    {isEn ? `Total: ${bulkResult.total_rows}` : `الإجمالي: ${bulkResult.total_rows}`}
                  </span>
                  <span className="rounded-full bg-safe-soft px-3 py-1 font-bold text-safe">
                    {isEn ? `New: ${bulkResult.new_count}` : `جديد: ${bulkResult.new_count}`}
                  </span>
                  <span className="rounded-full bg-brand-soft px-3 py-1 font-bold text-brand">
                    {isEn ? `Update: ${bulkResult.update_count}` : `تحديث: ${bulkResult.update_count}`}
                  </span>
                  {bulkResult.error_count > 0 && (
                    <span className="rounded-full bg-danger-soft px-3 py-1 font-bold text-danger">
                      {isEn ? `Errors: ${bulkResult.error_count}` : `أخطاء: ${bulkResult.error_count}`}
                    </span>
                  )}
                </div>

                <div className="max-h-64 overflow-auto rounded-xl border">
                  <table className="w-full text-[11px]">
                    <thead className="bg-canvas text-muted">
                      <tr>
                        <th className="p-2 text-start">#</th>
                        <th className="p-2 text-start">{isEn ? "Image" : "صورة"}</th>
                        <th className="p-2 text-start">{isEn ? "Product" : "المنتج"}</th>
                        <th className="p-2 text-start">{isEn ? "Price/Cost" : "سعر/تكلفة"}</th>
                        <th className="p-2 text-start">{isEn ? "Status" : "الحالة"}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {bulkResult.rows.map((row) => (
                        <tr key={row.row_number} className={row.action === "error" ? "bg-danger-soft/35" : ""}>
                          <td className="p-2">{row.row_number}</td>
                          <td className="p-2">
                            {row.image_url ? (
                              <img src={row.image_url} alt="" className="h-8 w-8 rounded object-cover" />
                            ) : "—"}
                          </td>
                          <td className="p-2 font-bold">{row.name_ar || "—"}</td>
                          <td className="p-2">{row.price_egp ?? "—"} / {row.cost_price_egp ?? "—"}</td>
                          <td className="p-2">
                            {row.action === "error" ? (
                              <span className="font-bold text-danger">{row.error}</span>
                            ) : row.action === "update" ? (
                              <span className="font-bold text-brand">{isEn ? "Update" : "تحديث"}</span>
                            ) : (
                              <span className="font-bold text-safe">{isEn ? "Create" : "جديد"}</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {bulkResult.dry_run && bulkResult.valid_rows > 0 && (
                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      disabled={bulkBusy}
                      onClick={() => void handleApplyBulkImport()}
                      className="min-h-10 rounded-xl bg-brand px-6 font-extrabold text-white"
                    >
                      {isEn
                        ? `Confirm Import (${bulkResult.valid_rows} rows)`
                        : `تأكيد الاستيراد (${bulkResult.valid_rows} صف صالح)`}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Product Create/Edit Modal */}
      {modalMode !== "closed" && (
        <div
          className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 p-0 backdrop-blur-xs sm:items-center sm:p-4"
          onClick={() => setModalMode("closed")}
        >
          <div
            className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-t-3xl bg-white p-5 shadow-xl sm:rounded-3xl sm:p-6"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-lg font-extrabold text-ink">
                {modalMode === "create"
                  ? isEn
                    ? "Add New Store Product"
                    : "إضافة منتج جديد للمتجر"
                  : isEn
                    ? "Edit Product, Image & Stock"
                    : "تعديل المنتج والصورة والمخزون"}
              </h3>
              <button
                type="button"
                onClick={() => setModalMode("closed")}
                className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted"
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={(e) => void handleSaveProductModal(e)} className="space-y-3 text-xs">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Name (AR) *" : "اسم المنتج (عربي) *"}</span>
                  <input
                    required
                    value={prodForm.name_ar}
                    onChange={(e) => setProdForm((p) => ({ ...p, name_ar: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Name (EN)" : "اسم المنتج (إنجليزي)"}</span>
                  <input
                    value={prodForm.name_en}
                    onChange={(e) => setProdForm((p) => ({ ...p, name_en: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Category" : "التصنيف"}</span>
                  <input
                    value={prodForm.category}
                    onChange={(e) => setProdForm((p) => ({ ...p, category: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Brand" : "العلامة التجارية"}</span>
                  <input
                    value={prodForm.brand}
                    onChange={(e) => setProdForm((p) => ({ ...p, brand: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Barcode (EAN)" : "الباركود"}</span>
                  <input
                    value={prodForm.barcode}
                    onChange={(e) => setProdForm((p) => ({ ...p, barcode: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <div className="grid grid-cols-2 gap-2">
                  <label className="space-y-1">
                    <span className="font-bold text-muted">{isEn ? "Pack size" : "الحجم"}</span>
                    <input
                      value={prodForm.pack_size_value}
                      onChange={(e) => setProdForm((p) => ({ ...p, pack_size_value: e.target.value }))}
                      className="min-h-10 w-full rounded-xl border px-3"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-bold text-muted">{isEn ? "Unit" : "الوحدة"}</span>
                    <select
                      value={prodForm.pack_size_unit}
                      onChange={(e) =>
                        setProdForm((p) => ({ ...p, pack_size_unit: e.target.value as CanonicalUnit }))
                      }
                      className="min-h-10 w-full rounded-xl border bg-white px-2"
                    >
                      <option value="pcs">pcs</option>
                      <option value="g">g</option>
                      <option value="ml">ml</option>
                    </select>
                  </label>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Price (EGP) *" : "سعر البيع *"}</span>
                  <input
                    required
                    value={prodForm.price_egp}
                    onChange={(e) => setProdForm((p) => ({ ...p, price_egp: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Cost (EGP) *" : "التكلفة *"}</span>
                  <input
                    required
                    value={prodForm.cost_price_egp}
                    onChange={(e) => setProdForm((p) => ({ ...p, cost_price_egp: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">{isEn ? "Discount %" : "خصم %"}</span>
                  <input
                    value={prodForm.markdown_pct}
                    onChange={(e) => setProdForm((p) => ({ ...p, markdown_pct: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-bold text-muted">
                    {modalMode === "create"
                      ? isEn
                        ? "Initial Qty"
                        : "الكمية المبدئية"
                      : isEn
                        ? "On-hand Qty"
                        : "الكمية المتاحة"}
                  </span>
                  <input
                    type="number"
                    min={0}
                    value={prodForm.on_hand_qty}
                    onChange={(e) => setProdForm((p) => ({ ...p, on_hand_qty: e.target.value }))}
                    className="min-h-10 w-full rounded-xl border px-3"
                  />
                </label>
              </div>

              {modalMode === "create" && featureFlags.enable_fefo_batches && (
                <div className="grid grid-cols-2 gap-3">
                  <label className="space-y-1">
                    <span className="font-bold text-muted">{isEn ? "Batch Expiry" : "تاريخ انتهاء الدفعة"}</span>
                    <input
                      type="date"
                      value={prodForm.initial_expires_at}
                      onChange={(e) => setProdForm((p) => ({ ...p, initial_expires_at: e.target.value }))}
                      className="min-h-10 w-full rounded-xl border px-3"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-bold text-muted">{isEn ? "Lot Code" : "كود الدفعة"}</span>
                    <input
                      value={prodForm.initial_lot_code}
                      onChange={(e) => setProdForm((p) => ({ ...p, initial_lot_code: e.target.value }))}
                      className="min-h-10 w-full rounded-xl border px-3"
                    />
                  </label>
                </div>
              )}

              {/* Image upload or URL */}
              <div className="space-y-2 rounded-2xl border bg-canvas/40 p-3">
                <span className="block font-bold text-ink">
                  {isEn ? "Product Image (Upload ≤ 2MB or paste URL)" : "صورة المنتج (رفع من جهازك ≤ 2MB أو رابط)"}
                </span>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    disabled={uploading}
                    onChange={(e) => void handleImagePick(e.target.files?.[0] ?? null)}
                    className="text-xs"
                  />
                  {uploading && <span className="text-brand font-bold">جاري الرفع…</span>}
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="url"
                    value={prodForm.image_url}
                    onChange={(e) => setProdForm((p) => ({ ...p, image_url: e.target.value }))}
                    placeholder="https://..."
                    className="min-h-9 flex-1 rounded-xl border bg-white px-3"
                  />
                  {prodForm.image_url && (
                    <img
                      src={prodForm.image_url}
                      alt="preview"
                      className="h-10 w-10 rounded-lg border object-cover"
                    />
                  )}
                </div>
              </div>

              {/* Canonical ingredient link */}
              <div className="space-y-1">
                <span className="font-bold text-muted">
                  {isEn
                    ? "Link to canonical ingredient (for Meal Planner & Safe Substitutes)"
                    : "ربط بمكون أساسي (لمخطط الوجبات والبدائل الآمنة — اختياري)"}
                </span>
                <input
                  value={ingQuery}
                  onChange={(e) => {
                    setIngQuery(e.target.value);
                    if (!e.target.value) setProdForm((p) => ({ ...p, primary_ingredient_id: "" }));
                  }}
                  placeholder={isEn ? "Search e.g. milk, rice..." : "ابحث مثل: لبن، أرز، دجاج..."}
                  className="min-h-9 w-full rounded-xl border px-3"
                />
                {ingResults.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {ingResults.map((ing) => (
                      <button
                        key={ing.id}
                        type="button"
                        onClick={() => {
                          setProdForm((p) => ({ ...p, primary_ingredient_id: ing.id }));
                          setIngQuery(ing.name_ar);
                          setIngResults([]);
                        }}
                        className="rounded-full border bg-brand-soft/60 px-2.5 py-1 text-[11px] font-bold text-brand"
                      >
                        {ing.name_ar}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap gap-4 pt-1">
                <label className="flex items-center gap-2 font-bold">
                  <input
                    type="checkbox"
                    checked={prodForm.is_perishable}
                    onChange={(e) => setProdForm((p) => ({ ...p, is_perishable: e.target.checked }))}
                  />
                  {isEn ? "Perishable (fresh/chilled)" : "منتج طازج / مبرد"}
                </label>
                <label className="flex items-center gap-2 font-bold">
                  <input
                    type="checkbox"
                    checked={prodForm.is_active}
                    onChange={(e) => setProdForm((p) => ({ ...p, is_active: e.target.checked }))}
                  />
                  {isEn ? "Visible in storefront" : "ظاهر في المتجر"}
                </label>
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setModalMode("closed")}
                  className="min-h-10 rounded-xl border px-4 font-bold text-muted"
                >
                  {isEn ? "Cancel" : "إلغاء"}
                </button>
                <button
                  type="submit"
                  disabled={busy === "modal-save" || uploading}
                  className="min-h-10 rounded-xl bg-brand px-6 font-extrabold text-white disabled:opacity-50"
                >
                  {busy === "modal-save"
                    ? "…"
                    : modalMode === "create"
                      ? isEn
                        ? "Create Product"
                        : "إضافة المنتج"
                      : isEn
                        ? "Save Changes"
                        : "حفظ التعديلات"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
