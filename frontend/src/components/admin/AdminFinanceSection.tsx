import { useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type ExpenseCategory,
  type ExpensePaymentMethod,
  type PurchasePaymentStatus,
  type SkuMarginHealth,
  type StaffPermissions,
  type StoreExpense,
  type StoreFinanceSummary,
  type SupplierPurchase,
} from "../../lib/api";
import { downloadExcelCsv } from "../../lib/csvExport";
import { pickLocalized, type Lang } from "../../lib/i18n";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  perms: StaffPermissions;
  margins: SkuMarginHealth[];
  summary: StoreFinanceSummary | null;
  expenses: StoreExpense[];
  purchases: SupplierPurchase[];
  onRefresh: () => Promise<void>;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

const EXPENSE_CATS: Array<{ value: ExpenseCategory; ar: string; en: string }> = [
  { value: "payroll", ar: "مرتبات وأجور", en: "Payroll" },
  { value: "rent", ar: "إيجار", en: "Rent" },
  { value: "utilities", ar: "كهرباء ومياه وإنترنت", en: "Utilities" },
  { value: "packaging", ar: "تغليف وأكياس", en: "Packaging" },
  { value: "marketing", ar: "دعاية وتسويق", en: "Marketing" },
  { value: "delivery", ar: "مصاريف توصيل", en: "Delivery Ops" },
  { value: "maintenance", ar: "صيانة", en: "Maintenance" },
  { value: "other", ar: "نفقات أخرى", en: "Other" },
];

export function AdminFinanceSection({
  lang,
  token,
  storeId,
  perms,
  margins,
  summary,
  expenses,
  purchases,
  onRefresh,
  onNotice,
}: Props) {
  const isEn = lang === "en";
  const [sub, setSub] = useState<"expenses" | "purchases">("expenses");
  const [busy, setBusy] = useState<string | null>(null);

  const [expForm, setExpForm] = useState({
    category: "payroll" as ExpenseCategory,
    title: "",
    payee_name: "",
    amount_egp: "",
    expense_date: new Date().toISOString().slice(0, 10),
    payment_method: "cash" as ExpensePaymentMethod,
    notes: "",
  });

  const [purForm, setPurForm] = useState({
    store_offer_id: "",
    product_name_snapshot: "",
    supplier_name: "",
    invoice_number: "",
    qty: "10",
    unit_cost_egp: "",
    expires_at: "2027-06-30",
    payment_status: "paid" as PurchasePaymentStatus,
    paid_amount_egp: "",
    notes: "",
  });

  const handleAddExpense = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("add-exp");
    onNotice(null);
    try {
      await api.createAdminExpense(
        storeId,
        {
          category: expForm.category,
          title: expForm.title.trim(),
          payee_name: expForm.payee_name.trim() || null,
          amount_egp: expForm.amount_egp,
          expense_date: expForm.expense_date || null,
          payment_method: expForm.payment_method,
          notes: expForm.notes.trim() || null,
        },
        token,
      );
      setExpForm((p) => ({ ...p, title: "", payee_name: "", amount_egp: "", notes: "" }));
      onNotice({
        tone: "ok",
        text: isEn
          ? "Expense recorded and reflected in Operating Profit."
          : "تم تسجيل القيد وخصمه من الربح التشغيلي فورًا.",
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteExpense = async (id: string) => {
    setBusy(`del-exp-${id}`);
    try {
      await api.deleteAdminExpense(storeId, id, token);
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleAddPurchase = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("add-pur");
    onNotice(null);
    try {
      const linked = margins.find((m) => m.store_offer_id === purForm.store_offer_id);
      await api.createAdminPurchase(
        storeId,
        {
          store_offer_id: purForm.store_offer_id || null,
          product_name_snapshot: (purForm.product_name_snapshot || linked?.name_ar || "مشتريات").trim(),
          supplier_name: purForm.supplier_name.trim(),
          invoice_number: purForm.invoice_number.trim() || null,
          qty: Math.max(1, Number(purForm.qty) || 1),
          unit_cost_egp: purForm.unit_cost_egp,
          expires_at: purForm.expires_at || null,
          payment_status: purForm.payment_status,
          paid_amount_egp: purForm.paid_amount_egp.trim() || null,
          notes: purForm.notes.trim() || null,
        },
        token,
      );
      setPurForm((p) => ({
        ...p,
        product_name_snapshot: "",
        supplier_name: "",
        invoice_number: "",
        unit_cost_egp: "",
        paid_amount_egp: "",
        notes: "",
      }));
      onNotice({
        tone: "ok",
        text: isEn
          ? "Purchase recorded & stock added (no P&L double-count)."
          : "تم تسجيل فاتورة المشتريات وإضافة الكمية للمخزون (دون ازدواج حساب في الأرباح).",
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleMarkPaid = async (p: SupplierPurchase) => {
    setBusy(`pay-${p.id}`);
    try {
      await api.updateAdminPurchasePayment(
        storeId,
        p.id,
        { payment_status: "paid", paid_amount_egp: p.total_cost_egp },
        token,
      );
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const exportExpenses = () => {
    downloadExcelCsv(
      "foodwise-expenses.csv",
      ["Date", "Category", "Title", "Payee", "Amount EGP", "Payment Method", "Notes"],
      expenses.map((e) => [
        e.expense_date,
        e.category,
        e.title,
        e.payee_name ?? "",
        e.amount_egp,
        e.payment_method,
        e.notes ?? "",
      ]),
    );
  };

  const exportPurchases = () => {
    downloadExcelCsv(
      "foodwise-purchases.csv",
      ["Date", "Supplier", "Invoice #", "Product", "Qty", "Unit Cost", "Total Cost", "Status", "Paid EGP"],
      purchases.map((p) => [
        p.purchase_date,
        p.supplier_name,
        p.invoice_number ?? "",
        p.product_name_snapshot,
        p.qty,
        p.unit_cost_egp,
        p.total_cost_egp,
        p.payment_status,
        p.paid_amount_egp,
      ]),
    );
  };

  return (
    <div className="space-y-5">
      {/* Zero double-counting KPI Strip */}
      {summary && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          {[
            { label: isEn ? "Payroll (30d)" : "المرتبات (30 يوم)", value: summary.total_payroll_egp, cls: "text-ink" },
            { label: isEn ? "Other OpEx" : "نفقات تشغيلية أخرى", value: summary.total_other_expenses_egp, cls: "text-muted" },
            { label: isEn ? "Total OpEx (in P&L)" : "إجمالي النفقات (تُخصم بالربح)", value: summary.total_expenses_egp, cls: "text-danger" },
            { label: isEn ? "Purchases (Stock)" : "المشتريات (أصل مخزون)", value: summary.total_purchases_egp, cls: "text-brand" },
            { label: isEn ? "Cash Paid" : "المدفوع للموردين", value: summary.purchases_cash_paid_egp, cls: "text-safe" },
            { label: isEn ? "Credit Due" : "آجل مستحق للموردين", value: summary.purchases_credit_due_egp, cls: "text-danger" },
          ].map((k) => (
            <div key={k.label} className="fw-card p-4">
              <span className="block text-[11px] font-bold text-muted">{k.label}</span>
              <strong className={`mt-1 block text-lg font-extrabold ${k.cls}`}>{k.value}</strong>
              <span className="text-[10px] text-muted">{isEn ? "EGP" : "ج.م"}</span>
            </div>
          ))}
        </div>
      )}

      <div className="rounded-2xl border border-brand/25 bg-brand-soft/50 px-4 py-2.5 text-xs font-semibold text-ink">
        {isEn
          ? "Accounting Rule: Payroll & OpEx deduct from Operating Profit directly. Supplier purchases increase Inventory & Cash Flow ONLY (cost is recognized via COGS when sold or Shrinkage when wasted — zero double-counting)."
          : "القاعدة المحاسبية: المرتبات والنفقات التشغيلية تُخصم مباشرة من الربح التشغيلي. فواتير المشتريات تُضاف للمخزون والتدفق النقدي فقط (وتُحسب تكلفتها كـ COGS عند البيع أو هالك عند التلف — صفر ازدواج حساب)."}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1.5 rounded-xl border bg-white p-1">
          <button
            type="button"
            onClick={() => setSub("expenses")}
            className={`min-h-9 rounded-lg px-4 text-xs font-extrabold ${
              sub === "expenses" ? "bg-brand text-white" : "text-muted hover:text-ink"
            }`}
          >
            {isEn ? `Payroll & OpEx (${expenses.length})` : `المرتبات والنفقات (${expenses.length})`}
          </button>
          <button
            type="button"
            onClick={() => setSub("purchases")}
            className={`min-h-9 rounded-lg px-4 text-xs font-extrabold ${
              sub === "purchases" ? "bg-brand text-white" : "text-muted hover:text-ink"
            }`}
          >
            {isEn ? `Supplier Purchases (${purchases.length})` : `فواتير المشتريات (${purchases.length})`}
          </button>
        </div>
        <button
          type="button"
          onClick={sub === "expenses" ? exportExpenses : exportPurchases}
          className="min-h-9 rounded-xl border bg-white px-4 text-xs font-bold text-ink hover:bg-canvas"
        >
          {isEn ? "Download Excel/CSV" : "تحميل Excel/CSV"}
        </button>
      </div>

      {sub === "expenses" && (
        <>
          {perms.can_manage_staff && (
            <form onSubmit={(e) => void handleAddExpense(e)} className="fw-card space-y-3 p-5 text-xs">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? "Record Payroll or Operating Expense" : "إضافة قيد مرتبات أو مصروف تشغيلي"}
              </h3>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                <select
                  value={expForm.category}
                  onChange={(e) => setExpForm((p) => ({ ...p, category: e.target.value as ExpenseCategory }))}
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  {EXPENSE_CATS.map((c) => (
                    <option key={c.value} value={c.value}>
                      {isEn ? c.en : c.ar}
                    </option>
                  ))}
                </select>
                <input
                  required
                  value={expForm.title}
                  onChange={(e) => setExpForm((p) => ({ ...p, title: e.target.value }))}
                  placeholder={isEn ? "Description (e.g. Jan Salaries)" : "البيان (مثال: مرتب شهر يناير)"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  value={expForm.payee_name}
                  onChange={(e) => setExpForm((p) => ({ ...p, payee_name: e.target.value }))}
                  placeholder={isEn ? "Employee / Payee (optional)" : "اسم الموظف / المستفيد (اختياري)"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  required
                  value={expForm.amount_egp}
                  onChange={(e) => setExpForm((p) => ({ ...p, amount_egp: e.target.value }))}
                  placeholder={isEn ? "Amount EGP *" : "المبلغ ج.م *"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  type="date"
                  value={expForm.expense_date}
                  onChange={(e) => setExpForm((p) => ({ ...p, expense_date: e.target.value }))}
                  className="min-h-10 rounded-xl border px-3"
                />
                <select
                  value={expForm.payment_method}
                  onChange={(e) =>
                    setExpForm((p) => ({ ...p, payment_method: e.target.value as ExpensePaymentMethod }))
                  }
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="cash">{isEn ? "Cash" : "كاش"}</option>
                  <option value="bank_transfer">{isEn ? "Bank Transfer" : "تحويل بنكي"}</option>
                  <option value="instapay">InstaPay</option>
                  <option value="petty_cash">{isEn ? "Petty Cash" : "عهدة"}</option>
                </select>
              </div>
              <button
                type="submit"
                disabled={busy === "add-exp"}
                className="min-h-10 rounded-xl bg-brand px-6 font-extrabold text-white"
              >
                {busy === "add-exp" ? "…" : isEn ? "Save Expense" : "حفظ القيد"}
              </button>
            </form>
          )}

          <section className="fw-card space-y-2 p-5 text-xs">
            {expenses.length === 0 ? (
              <p className="text-muted">
                {isEn ? "No expenses recorded yet." : "لا توجد قيود مصروفات أو مرتبات مسجلة بعد."}
              </p>
            ) : (
              expenses.map((e) => (
                <div key={e.id} className="flex flex-wrap items-center justify-between gap-2 border-b py-2">
                  <div>
                    <strong className="text-ink">{e.title}</strong>{" "}
                    <span className="rounded-full bg-canvas px-2 py-0.5 text-[10px] font-bold text-muted">
                      {e.category}
                    </span>{" "}
                    {e.payee_name && <span className="text-muted">· {e.payee_name}</span>}
                    <div className="text-[10px] text-muted">
                      {e.expense_date} · {e.payment_method}
                    </div>
                  </div>
                  <div className="flex items-center gap-3">
                    <strong className="text-danger">-{e.amount_egp} EGP</strong>
                    {perms.can_manage_staff && (
                      <button
                        type="button"
                        disabled={busy === `del-exp-${e.id}`}
                        onClick={() => void handleDeleteExpense(e.id)}
                        className="text-[11px] font-bold text-muted hover:text-danger"
                      >
                        {isEn ? "Delete" : "حذف"}
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </section>
        </>
      )}

      {sub === "purchases" && (
        <>
          {(perms.can_edit_prices || perms.can_manage_staff) && (
            <form onSubmit={(e) => void handleAddPurchase(e)} className="fw-card space-y-3 p-5 text-xs">
              <h3 className="text-sm font-extrabold text-ink">
                {isEn ? "Record Supplier Purchase Invoice" : "تسجيل فاتورة مشتريات مورد"}
              </h3>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                <select
                  value={purForm.store_offer_id}
                  onChange={(e) => {
                    const m = margins.find((x) => x.store_offer_id === e.target.value);
                    setPurForm((p) => ({
                      ...p,
                      store_offer_id: e.target.value,
                      product_name_snapshot: m ? m.name_ar : p.product_name_snapshot,
                      unit_cost_egp: m ? m.cost_price_egp : p.unit_cost_egp,
                    }));
                  }}
                  className="min-h-10 rounded-xl border bg-white px-2.5"
                >
                  <option value="">{isEn ? "Link to product (optional)" : "ربط بمنتج للمخزون (اختياري)"}</option>
                  {margins.map((m) => (
                    <option key={m.store_offer_id} value={m.store_offer_id}>
                      {pickLocalized(lang, m.name_ar, m.name_en)}
                    </option>
                  ))}
                </select>
                <input
                  required
                  value={purForm.product_name_snapshot}
                  onChange={(e) => setPurForm((p) => ({ ...p, product_name_snapshot: e.target.value }))}
                  placeholder={isEn ? "Item / Invoice label *" : "الصنف / بيان الفاتورة *"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  required
                  value={purForm.supplier_name}
                  onChange={(e) => setPurForm((p) => ({ ...p, supplier_name: e.target.value }))}
                  placeholder={isEn ? "Supplier name *" : "اسم المورد *"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  value={purForm.invoice_number}
                  onChange={(e) => setPurForm((p) => ({ ...p, invoice_number: e.target.value }))}
                  placeholder={isEn ? "Invoice #" : "رقم الفاتورة"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  type="number"
                  min={1}
                  required
                  value={purForm.qty}
                  onChange={(e) => setPurForm((p) => ({ ...p, qty: e.target.value }))}
                  placeholder={isEn ? "Qty *" : "الكمية *"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <input
                  required
                  value={purForm.unit_cost_egp}
                  onChange={(e) => setPurForm((p) => ({ ...p, unit_cost_egp: e.target.value }))}
                  placeholder={isEn ? "Unit cost EGP *" : "تكلفة الوحدة ج.م *"}
                  className="min-h-10 rounded-xl border px-3"
                />
                <select
                  value={purForm.payment_status}
                  onChange={(e) =>
                    setPurForm((p) => ({ ...p, payment_status: e.target.value as PurchasePaymentStatus }))
                  }
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="paid">{isEn ? "Paid Cash" : "مدفوعة بالكامل"}</option>
                  <option value="credit">{isEn ? "Credit (Pay later)" : "آجل للمورد"}</option>
                  <option value="partial">{isEn ? "Partial Payment" : "مدفوعة جزئيًا"}</option>
                </select>
                {purForm.payment_status === "partial" && (
                  <input
                    value={purForm.paid_amount_egp}
                    onChange={(e) => setPurForm((p) => ({ ...p, paid_amount_egp: e.target.value }))}
                    placeholder={isEn ? "Paid amount EGP" : "المبلغ المدفوع ج.م"}
                    className="min-h-10 rounded-xl border px-3"
                  />
                )}
                <input
                  type="date"
                  value={purForm.expires_at}
                  onChange={(e) => setPurForm((p) => ({ ...p, expires_at: e.target.value }))}
                  className="min-h-10 rounded-xl border px-3"
                />
              </div>
              <button
                type="submit"
                disabled={busy === "add-pur"}
                className="min-h-10 rounded-xl bg-safe px-6 font-extrabold text-white"
              >
                {busy === "add-pur" ? "…" : isEn ? "Record Purchase" : "تسجيل الفاتورة وإضافة للمخزون"}
              </button>
            </form>
          )}

          <section className="fw-card space-y-2 p-5 text-xs">
            {purchases.length === 0 ? (
              <p className="text-muted">
                {isEn ? "No supplier purchases recorded yet." : "لا توجد فواتير مشتريات مسجلة بعد."}
              </p>
            ) : (
              purchases.map((p) => (
                <div key={p.id} className="flex flex-wrap items-center justify-between gap-2 border-b py-2">
                  <div>
                    <strong className="text-ink">{p.product_name_snapshot}</strong>{" "}
                    <span className="text-muted">· {p.supplier_name} (x{p.qty})</span>
                    <div className="text-[10px] text-muted">
                      {p.purchase_date} · {p.invoice_number || "—"} · {p.payment_status}
                    </div>
                  </div>
                  <div className="flex items-center gap-3">
                    <strong className="text-brand">{p.total_cost_egp} EGP</strong>
                    {p.payment_status !== "paid" && (
                      <button
                        type="button"
                        disabled={busy === `pay-${p.id}`}
                        onClick={() => void handleMarkPaid(p)}
                        className="rounded-lg bg-safe-soft px-2.5 py-1 text-[11px] font-bold text-safe"
                      >
                        {isEn ? "Mark Paid" : "تسديد"}
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </section>
        </>
      )}
    </div>
  );
}
