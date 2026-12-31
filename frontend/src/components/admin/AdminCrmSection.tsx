import { useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type AutomationTrigger,
  type CustomerCrmSummary,
  type CustomerSegment,
  type DiscountType,
  type OfferAutomation,
  type SkuMarginHealth,
  type StoreOfferPromo,
} from "../../lib/api";
import { downloadExcelCsv } from "../../lib/csvExport";
import { pickLocalized, type Lang } from "../../lib/i18n";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  customers: CustomerCrmSummary[];
  offers: StoreOfferPromo[];
  automations: OfferAutomation[];
  margins: SkuMarginHealth[];
  onRefresh: () => Promise<void>;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

const SEG_META: Record<CustomerSegment, { ar: string; en: string; cls: string }> = {
  vip: { ar: "VIP مميز", en: "VIP", cls: "bg-brand text-white" },
  occasional: { ar: "نشط", en: "Occasional", cls: "bg-safe-soft text-safe" },
  new: { ar: "جديد", en: "New", cls: "bg-canvas text-ink" },
  at_risk: { ar: "غائب", en: "At Risk", cls: "bg-danger-soft text-danger" },
};

export function AdminCrmSection({
  lang,
  token,
  storeId,
  customers,
  offers,
  automations,
  margins,
  onRefresh,
  onNotice,
}: Props) {
  const isEn = lang === "en";
  const [sub, setSub] = useState<"customers" | "offers" | "automations">("customers");
  const [segFilter, setSegFilter] = useState<"" | CustomerSegment>("");
  const [busy, setBusy] = useState<string | null>(null);

  // Send Notification Form
  const [notifForm, setNotifForm] = useState({
    targetMode: "segment" as "all" | "segment" | "user",
    customer_segment: "vip" as CustomerSegment,
    target_user_id: "",
    title: "",
    body: "",
  });

  // Promo Offer Form
  const [offerForm, setOfferForm] = useState({
    targetMode: "all" as "all" | "segment" | "user",
    customer_segment: "vip" as CustomerSegment,
    target_user_id: "",
    store_offer_id: "",
    title_ar: "",
    discount_type: "percent" as DiscountType,
    discount_value: "10",
    min_order_egp: "0",
    max_uses_per_user: 1,
    valid_days: 14,
    notify_customers: true,
  });

  // Automation Rule Form
  const [autoForm, setAutoForm] = useState({
    name_ar: "",
    trigger_type: "first_order_delivered" as AutomationTrigger,
    trigger_threshold: 1,
    store_offer_id: "",
    discount_type: "percent" as DiscountType,
    discount_value: "10",
    min_order_egp: "0",
    valid_days: 7,
    notif_title_ar: "هديتك بعد أول طلب 🎁",
    notif_body_ar: "شكرًا لطلبك الأول! حصلت على خصم خاص على طلبك القادم.",
  });

  const filteredCustomers = customers.filter((c) =>
    !segFilter ? true : c.computed_segment === segFilter || c.customer_segment === segFilter,
  );

  const handleSendNotif = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("send-notif");
    onNotice(null);
    try {
      const res = await api.sendAdminNotification(
        storeId,
        {
          target_user_id: notifForm.targetMode === "user" ? notifForm.target_user_id || null : null,
          customer_segment: notifForm.targetMode === "segment" ? notifForm.customer_segment : null,
          title: notifForm.title.trim(),
          body: notifForm.body.trim(),
        },
        token,
      );
      setNotifForm((p) => ({ ...p, title: "", body: "" }));
      onNotice({
        tone: "ok",
        text: isEn
          ? `Notification sent to ${res.sent_count} customer(s)!`
          : `تم إرسال الإشعار إلى ${res.sent_count} عميل بنجاح!`,
      });
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleCreateOffer = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("create-offer");
    onNotice(null);
    try {
      await api.createAdminPromoOffer(
        storeId,
        {
          target_user_id: offerForm.targetMode === "user" ? offerForm.target_user_id || null : null,
          customer_segment: offerForm.targetMode === "segment" ? offerForm.customer_segment : null,
          store_offer_id: offerForm.store_offer_id || null,
          title_ar: offerForm.title_ar.trim(),
          discount_type: offerForm.discount_type,
          discount_value: offerForm.discount_value,
          min_order_egp: offerForm.min_order_egp || "0",
          max_uses_per_user: Number(offerForm.max_uses_per_user) || 1,
          valid_days: Number(offerForm.valid_days) || 14,
          notify_customers: offerForm.notify_customers,
        },
        token,
      );
      setOfferForm((p) => ({ ...p, title_ar: "" }));
      onNotice({
        tone: "ok",
        text: isEn ? "Targeted offer created!" : "تم إنشاء العرض المخصص وإرسال إشعار للعملاء!",
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleCreateAuto = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("create-auto");
    onNotice(null);
    try {
      await api.createAdminAutomation(
        storeId,
        {
          name_ar: autoForm.name_ar.trim(),
          trigger_type: autoForm.trigger_type,
          trigger_threshold: Number(autoForm.trigger_threshold) || 1,
          store_offer_id: autoForm.store_offer_id || null,
          discount_type: autoForm.discount_type,
          discount_value: autoForm.discount_value,
          min_order_egp: autoForm.min_order_egp || "0",
          valid_days: Number(autoForm.valid_days) || 7,
          notif_title_ar: autoForm.notif_title_ar.trim(),
          notif_body_ar: autoForm.notif_body_ar.trim(),
        },
        token,
      );
      setAutoForm((p) => ({ ...p, name_ar: "" }));
      onNotice({
        tone: "ok",
        text: isEn ? "Automation rule activated!" : "تم تفعيل قاعدة العروض المؤتمتة بنجاح!",
      });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1.5 rounded-xl border bg-white p-1">
          <button
            type="button"
            onClick={() => setSub("customers")}
            className={`min-h-9 rounded-lg px-3.5 text-xs font-extrabold ${sub === "customers" ? "bg-brand text-white" : "text-muted hover:text-ink"}`}
          >
            {isEn ? `Customers & Notify (${customers.length})` : `العملاء والرسائل (${customers.length})`}
          </button>
          <button
            type="button"
            onClick={() => setSub("offers")}
            className={`min-h-9 rounded-lg px-3.5 text-xs font-extrabold ${sub === "offers" ? "bg-brand text-white" : "text-muted hover:text-ink"}`}
          >
            {isEn ? `Targeted Offers (${offers.length})` : `العروض المخصصة (${offers.length})`}
          </button>
          <button
            type="button"
            onClick={() => setSub("automations")}
            className={`min-h-9 rounded-lg px-3.5 text-xs font-extrabold ${sub === "automations" ? "bg-brand text-white" : "text-muted hover:text-ink"}`}
          >
            {isEn ? `Automations (${automations.length})` : `العروض المؤتمتة (${automations.length})`}
          </button>
        </div>
        {sub === "customers" && (
          <button
            type="button"
            onClick={() =>
              downloadExcelCsv(
                "foodwise-customers-crm.csv",
                ["Name", "Phone", "Segment", "Orders", "Delivered", "Total Spent EGP", "Last Order"],
                filteredCustomers.map((c) => [c.full_name, c.phone ?? "", c.computed_segment, c.orders_count, c.delivered_count, c.total_spent_egp, c.last_order_at ?? ""]),
              )
            }
            className="min-h-9 rounded-xl border bg-white px-3.5 text-xs font-bold hover:bg-canvas"
          >
            {isEn ? "Export CSV" : "تحميل CSV"}
          </button>
        )}
      </div>

      {/* Sub-tab 1: Customers & Send Notifications */}
      {sub === "customers" && (
        <div className="space-y-5">
          <form onSubmit={(e) => void handleSendNotif(e)} className="fw-card space-y-3 p-5 text-xs">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Send Notification to Customer / Segment" : "إرسال إشعار مباشر لعميل أو شريحة"}
            </h3>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <select
                value={notifForm.targetMode}
                onChange={(e) => setNotifForm((p) => ({ ...p, targetMode: e.target.value as "all" | "segment" | "user" }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="all">{isEn ? "All Customers" : "جميع العملاء"}</option>
                <option value="segment">{isEn ? "By Segment (VIP / New...)" : "حسب الشريحة (VIP / جديد...)"}</option>
                <option value="user">{isEn ? "Specific Customer" : "عميل محدد"}</option>
              </select>
              {notifForm.targetMode === "segment" && (
                <select
                  value={notifForm.customer_segment}
                  onChange={(e) => setNotifForm((p) => ({ ...p, customer_segment: e.target.value as CustomerSegment }))}
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="vip">VIP مميز</option>
                  <option value="occasional">نشط</option>
                  <option value="new">جديد</option>
                  <option value="at_risk">غائب (معرض للفقد)</option>
                </select>
              )}
              {notifForm.targetMode === "user" && (
                <select
                  required
                  value={notifForm.target_user_id}
                  onChange={(e) => setNotifForm((p) => ({ ...p, target_user_id: e.target.value }))}
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="">{isEn ? "Choose customer..." : "اختر العميل..."}</option>
                  {customers.map((c) => (
                    <option key={c.user_id} value={c.user_id}>
                      {c.full_name || c.user_id.slice(0, 8)} ({c.computed_segment})
                    </option>
                  ))}
                </select>
              )}
              <input
                required
                value={notifForm.title}
                onChange={(e) => setNotifForm((p) => ({ ...p, title: e.target.value }))}
                placeholder={isEn ? "Notification title *" : "عنوان الإشعار *"}
                className="min-h-10 rounded-xl border px-3"
              />
            </div>
            <div className="flex flex-wrap gap-2">
              <input
                required
                value={notifForm.body}
                onChange={(e) => setNotifForm((p) => ({ ...p, body: e.target.value }))}
                placeholder={isEn ? "Message text for customer..." : "نص الرسالة للعميل..."}
                className="min-h-10 flex-1 rounded-xl border px-3"
              />
              <button
                type="submit"
                disabled={busy === "send-notif"}
                className="min-h-10 rounded-xl bg-brand px-6 font-extrabold text-white"
              >
                {busy === "send-notif" ? "…" : isEn ? "Send Notification" : "إرسال الإشعار"}
              </button>
            </div>
          </form>

          <section className="fw-card space-y-3 p-5 text-xs">
            <div className="flex flex-wrap gap-1.5">
              {(["", "vip", "occasional", "new", "at_risk"] as const).map((s) => (
                <button
                  key={s || "all"}
                  type="button"
                  onClick={() => setSegFilter(s)}
                  className={`rounded-full px-3 py-1 font-bold ${segFilter === s ? "bg-ink text-white" : "border bg-white text-muted"}`}
                >
                  {!s ? (isEn ? "All" : "الكل") : isEn ? SEG_META[s].en : SEG_META[s].ar}
                </button>
              ))}
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[600px] text-xs">
                <thead>
                  <tr className="border-b text-muted">
                    <th className="py-2 text-start">{isEn ? "Customer" : "العميل"}</th>
                    <th className="py-2 text-start">{isEn ? "Segment" : "الشريحة"}</th>
                    <th className="py-2 text-start">{isEn ? "Orders" : "الطلبات"}</th>
                    <th className="py-2 text-start">{isEn ? "Total Spent" : "إجمالي الإنفاق"}</th>
                    <th className="py-2 text-start" />
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {filteredCustomers.map((c) => (
                    <tr key={c.user_id}>
                      <td className="py-2.5 font-bold text-ink">
                        {c.full_name || c.user_id.slice(0, 8)}
                        <div className="text-[10px] font-normal text-muted">{c.phone || "—"}</div>
                      </td>
                      <td className="py-2">
                        <span className={`rounded-full px-2.5 py-0.5 text-[10px] font-extrabold ${SEG_META[c.computed_segment].cls}`}>
                          {isEn ? SEG_META[c.computed_segment].en : SEG_META[c.computed_segment].ar}
                        </span>
                      </td>
                      <td className="py-2 font-bold">{c.delivered_count} / {c.orders_count}</td>
                      <td className="py-2 font-extrabold text-brand">{c.total_spent_egp} EGP</td>
                      <td className="py-2 text-end">
                        <button
                          type="button"
                          onClick={() =>
                            setNotifForm((p) => ({
                              ...p,
                              targetMode: "user",
                              target_user_id: c.user_id,
                            }))
                          }
                          className="rounded-lg border px-2.5 py-1 font-bold hover:bg-canvas"
                        >
                          {isEn ? "Message" : "مراسلة"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}

      {/* Sub-tab 2: Targeted Offers */}
      {sub === "offers" && (
        <div className="space-y-5">
          <form onSubmit={(e) => void handleCreateOffer(e)} className="fw-card space-y-3 p-5 text-xs">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Create Targeted Offer (Cart or Specific Product)" : "إنشاء عرض مخصص (للسلة أو لمنتج معين)"}
            </h3>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <input
                required
                value={offerForm.title_ar}
                onChange={(e) => setOfferForm((p) => ({ ...p, title_ar: e.target.value }))}
                placeholder={isEn ? "Offer title (AR) *" : "عنوان العرض *"}
                className="min-h-10 rounded-xl border px-3"
              />
              <select
                value={offerForm.targetMode}
                onChange={(e) => setOfferForm((p) => ({ ...p, targetMode: e.target.value as "all" | "segment" | "user" }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="all">{isEn ? "All Customers" : "لكل العملاء"}</option>
                <option value="segment">{isEn ? "Customer Segment" : "لشريحة عملاء"}</option>
                <option value="user">{isEn ? "Specific Customer" : "لعميل محدد"}</option>
              </select>
              {offerForm.targetMode === "segment" && (
                <select
                  value={offerForm.customer_segment}
                  onChange={(e) => setOfferForm((p) => ({ ...p, customer_segment: e.target.value as CustomerSegment }))}
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="vip">VIP مميز</option>
                  <option value="occasional">نشط</option>
                  <option value="new">جديد</option>
                  <option value="at_risk">غائب</option>
                </select>
              )}
              {offerForm.targetMode === "user" && (
                <select
                  required
                  value={offerForm.target_user_id}
                  onChange={(e) => setOfferForm((p) => ({ ...p, target_user_id: e.target.value }))}
                  className="min-h-10 rounded-xl border bg-white px-3"
                >
                  <option value="">{isEn ? "Select customer" : "اختر العميل"}</option>
                  {customers.map((c) => (
                    <option key={c.user_id} value={c.user_id}>{c.full_name || c.user_id.slice(0, 8)}</option>
                  ))}
                </select>
              )}
              <select
                value={offerForm.store_offer_id}
                onChange={(e) => setOfferForm((p) => ({ ...p, store_offer_id: e.target.value }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="">{isEn ? "Entire cart" : "على إجمالي السلة"}</option>
                {margins.map((m) => (
                  <option key={m.store_offer_id} value={m.store_offer_id}>
                    {pickLocalized(lang, m.name_ar, m.name_en)}
                  </option>
                ))}
              </select>
              <select
                value={offerForm.discount_type}
                onChange={(e) => setOfferForm((p) => ({ ...p, discount_type: e.target.value as DiscountType }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="percent">{isEn ? "Percentage (%)" : "نسبة مئوية (%)"}</option>
                <option value="fixed">{isEn ? "Fixed (EGP)" : "مبلغ ثابت (ج.م)"}</option>
              </select>
              <input
                required
                value={offerForm.discount_value}
                onChange={(e) => setOfferForm((p) => ({ ...p, discount_value: e.target.value }))}
                placeholder={isEn ? "Discount value *" : "قيمة الخصم *"}
                className="min-h-10 rounded-xl border px-3"
              />
              <input
                value={offerForm.min_order_egp}
                onChange={(e) => setOfferForm((p) => ({ ...p, min_order_egp: e.target.value }))}
                placeholder={isEn ? "Min order EGP" : "الحد الأدنى للطلب"}
                className="min-h-10 rounded-xl border px-3"
              />
              <input
                type="number"
                min={1}
                value={offerForm.valid_days}
                onChange={(e) => setOfferForm((p) => ({ ...p, valid_days: Number(e.target.value) }))}
                placeholder={isEn ? "Valid days" : "الصلاحية بالأيام"}
                className="min-h-10 rounded-xl border px-3"
              />
              <label className="flex items-center gap-2 font-bold">
                <input
                  type="checkbox"
                  checked={offerForm.notify_customers}
                  onChange={(e) => setOfferForm((p) => ({ ...p, notify_customers: e.target.checked }))}
                />
                {isEn ? "Notify customers now" : "إرسال إشعار فوري للعملاء"}
              </label>
            </div>
            <button
              type="submit"
              disabled={busy === "create-offer"}
              className="min-h-10 rounded-xl bg-brand px-6 font-extrabold text-white"
            >
              {busy === "create-offer" ? "…" : isEn ? "Publish Offer" : "نشر العرض"}
            </button>
          </form>

          <section className="fw-card space-y-2 p-5 text-xs">
            {offers.length === 0 ? (
              <p className="text-muted">{isEn ? "No targeted offers yet." : "لا توجد عروض مخصصة بعد."}</p>
            ) : (
              offers.map((o) => (
                <div key={o.id} className="flex flex-wrap items-center justify-between gap-2 border-b py-2.5">
                  <div>
                    <strong className="text-ink">{o.title_ar || "عرض"}</strong>{" "}
                    <span className="rounded-full bg-safe-soft px-2 py-0.5 text-[10px] font-extrabold text-safe">
                      {o.discount_type === "percent" ? `${o.discount_value}%` : `${o.discount_value} EGP`}
                    </span>
                    <div className="text-[10px] text-muted">
                      {o.product_name_ar ? `منتج: ${o.product_name_ar}` : "إجمالي السلة"} ·{" "}
                      {o.target_user_name ? `العميل: ${o.target_user_name}` : o.customer_segment ? `شريحة: ${o.customer_segment}` : "الكل"}
                    </div>
                  </div>
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      onClick={() => void api.updateAdminPromoOffer(storeId, o.id, { is_active: !o.is_active }, token).then(onRefresh)}
                      className="rounded-lg border px-2.5 py-1 font-bold"
                    >
                      {o.is_active ? (isEn ? "Pause" : "إيقاف") : isEn ? "Enable" : "تفعيل"}
                    </button>
                    <button
                      type="button"
                      onClick={() => void api.deleteAdminPromoOffer(storeId, o.id, token).then(onRefresh)}
                      className="rounded-lg bg-danger-soft px-2.5 py-1 font-bold text-danger"
                    >
                      {isEn ? "Delete" : "حذف"}
                    </button>
                  </div>
                </div>
              ))
            )}
          </section>
        </div>
      )}

      {/* Sub-tab 3: Automated Rules */}
      {sub === "automations" && (
        <div className="space-y-5">
          <form onSubmit={(e) => void handleCreateAuto(e)} className="fw-card space-y-3 p-5 text-xs">
            <h3 className="text-sm font-extrabold text-ink">
              {isEn ? "Create Automated Offer Rule" : "إضافة قاعدة عروض مؤتمتة"}
            </h3>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <input
                required
                value={autoForm.name_ar}
                onChange={(e) => setAutoForm((p) => ({ ...p, name_ar: e.target.value }))}
                placeholder={isEn ? "Rule name *" : "اسم القاعدة (مثال: مكافأة أول طلب) *"}
                className="min-h-10 rounded-xl border px-3"
              />
              <select
                value={autoForm.trigger_type}
                onChange={(e) => setAutoForm((p) => ({ ...p, trigger_type: e.target.value as AutomationTrigger }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="first_order_delivered">{isEn ? "After 1st Delivered Order" : "تلقائيًا بعد أول طلب مكتمل"}</option>
                <option value="nth_order_delivered">{isEn ? "Every N Delivered Orders" : "تلقائيًا بعد كل N طلبات"}</option>
              </select>
              {autoForm.trigger_type === "nth_order_delivered" && (
                <input
                  type="number"
                  min={2}
                  value={autoForm.trigger_threshold}
                  onChange={(e) => setAutoForm((p) => ({ ...p, trigger_threshold: Number(e.target.value) }))}
                  placeholder={isEn ? "Every N orders" : "كل كم طلب (مثال: 5)"}
                  className="min-h-10 rounded-xl border px-3"
                />
              )}
              <select
                value={autoForm.store_offer_id}
                onChange={(e) => setAutoForm((p) => ({ ...p, store_offer_id: e.target.value }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="">{isEn ? "Entire cart" : "على إجمالي السلة"}</option>
                {margins.map((m) => (
                  <option key={m.store_offer_id} value={m.store_offer_id}>
                    {pickLocalized(lang, m.name_ar, m.name_en)}
                  </option>
                ))}
              </select>
              <select
                value={autoForm.discount_type}
                onChange={(e) => setAutoForm((p) => ({ ...p, discount_type: e.target.value as DiscountType }))}
                className="min-h-10 rounded-xl border bg-white px-3"
              >
                <option value="percent">{isEn ? "Percent (%)" : "نسبة (%)"}</option>
                <option value="fixed">{isEn ? "Fixed (EGP)" : "مبلغ ثابت (ج.م)"}</option>
              </select>
              <input
                required
                value={autoForm.discount_value}
                onChange={(e) => setAutoForm((p) => ({ ...p, discount_value: e.target.value }))}
                placeholder={isEn ? "Discount value" : "قيمة الخصم"}
                className="min-h-10 rounded-xl border px-3"
              />
              <input
                required
                value={autoForm.notif_title_ar}
                onChange={(e) => setAutoForm((p) => ({ ...p, notif_title_ar: e.target.value }))}
                placeholder={isEn ? "Notification title" : "عنوان الإشعار التلقائي"}
                className="min-h-10 rounded-xl border px-3"
              />
              <input
                required
                value={autoForm.notif_body_ar}
                onChange={(e) => setAutoForm((p) => ({ ...p, notif_body_ar: e.target.value }))}
                placeholder={isEn ? "Notification body" : "نص الإشعار التلقائي"}
                className="min-h-10 rounded-xl border px-3 sm:col-span-2"
              />
            </div>
            <button
              type="submit"
              disabled={busy === "create-auto"}
              className="min-h-10 rounded-xl bg-safe px-6 font-extrabold text-white"
            >
              {busy === "create-auto" ? "…" : isEn ? "Activate Rule" : "تفعيل القاعدة التلقائية"}
            </button>
          </form>

          <section className="fw-card space-y-2 p-5 text-xs">
            {automations.length === 0 ? (
              <p className="text-muted">{isEn ? "No automation rules yet." : "لا توجد قواعد أتمتة بعد."}</p>
            ) : (
              automations.map((a) => (
                <div key={a.id} className="flex flex-wrap items-center justify-between gap-2 border-b py-2.5">
                  <div>
                    <strong className="text-ink">{a.name_ar}</strong>{" "}
                    <span className="rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-bold text-brand">
                      {a.trigger_type === "first_order_delivered" ? "بعد أول طلب" : `كل ${a.trigger_threshold} طلبات`}
                    </span>
                    <div className="text-[10px] text-muted">
                      {a.discount_type === "percent" ? `${a.discount_value}%` : `${a.discount_value} EGP`} ·{" "}
                      {a.product_name_ar ? `منتج: ${a.product_name_ar}` : "إجمالي السلة"}
                    </div>
                  </div>
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      onClick={() => void api.updateAdminAutomation(storeId, a.id, { is_active: !a.is_active }, token).then(onRefresh)}
                      className="rounded-lg border px-2.5 py-1 font-bold"
                    >
                      {a.is_active ? (isEn ? "Pause" : "إيقاف") : isEn ? "Enable" : "تفعيل"}
                    </button>
                    <button
                      type="button"
                      onClick={() => void api.deleteAdminAutomation(storeId, a.id, token).then(onRefresh)}
                      className="rounded-lg bg-danger-soft px-2.5 py-1 font-bold text-danger"
                    >
                      {isEn ? "Delete" : "حذف"}
                    </button>
                  </div>
                </div>
              ))
            )}
          </section>
        </div>
      )}
    </div>
  );
}
