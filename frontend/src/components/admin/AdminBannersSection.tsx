import { useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type BannerCtaTarget,
  type BannerTheme,
  type StaffPermissions,
  type StoreBanner,
} from "../../lib/api";
import { uploadStoreMedia } from "../../lib/mediaUpload";
import { pickLocalized, type Lang } from "../../lib/i18n";

interface Props {
  lang: Lang;
  token: string;
  storeId: string;
  perms: StaffPermissions;
  banners: StoreBanner[];
  onRefresh: () => Promise<void>;
  onNotice: (n: { tone: "ok" | "danger" | "warn"; text: string } | null) => void;
}

const THEME_CLASSES: Record<BannerTheme, string> = {
  brand: "from-[#F96302] via-[#ea580c] to-[#182230]",
  emerald: "from-[#047857] via-[#059669] to-[#0f172a]",
  navy: "from-[#0f172a] via-[#1e3a8a] to-[#334155]",
  sunset: "from-[#be123c] via-[#f97316] to-[#facc15]",
};

export function AdminBannersSection({
  lang,
  token,
  storeId,
  perms,
  banners,
  onRefresh,
  onNotice,
}: Props) {
  const isEn = lang === "en";
  const [busy, setBusy] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [form, setForm] = useState({
    title_ar: "",
    title_en: "",
    subtitle_ar: "",
    subtitle_en: "",
    badge_text_ar: "",
    badge_text_en: "",
    image_url: "",
    gradient_theme: "brand" as BannerTheme,
    cta_target: "store" as BannerCtaTarget,
    sort_order: 0,
    is_active: true,
  });

  const handleUpload = async (file: File | null) => {
    if (!file) return;
    setUploading(true);
    try {
      const url = await uploadStoreMedia(storeId, file);
      setForm((p) => ({ ...p, image_url: url }));
      onNotice({ tone: "ok", text: isEn ? "Banner image uploaded." : "تم رفع صورة البانر." });
    } catch (err) {
      onNotice({
        tone: "danger",
        text: err instanceof Error ? err.message : isEn ? "Upload failed" : "فشل رفع الصورة",
      });
    } finally {
      setUploading(false);
    }
  };

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (!form.title_ar.trim()) return;
    setBusy("create");
    try {
      await api.createAdminBanner(
        storeId,
        {
          title_ar: form.title_ar.trim(),
          title_en: form.title_en.trim() || null,
          subtitle_ar: form.subtitle_ar.trim() || null,
          subtitle_en: form.subtitle_en.trim() || null,
          badge_text_ar: form.badge_text_ar.trim() || null,
          badge_text_en: form.badge_text_en.trim() || null,
          image_url: form.image_url.trim() || null,
          gradient_theme: form.gradient_theme,
          cta_target: form.cta_target,
          sort_order: Number(form.sort_order) || 0,
          is_active: form.is_active,
        },
        token,
      );
      setForm({
        title_ar: "",
        title_en: "",
        subtitle_ar: "",
        subtitle_en: "",
        badge_text_ar: "",
        badge_text_en: "",
        image_url: "",
        gradient_theme: "brand",
        cta_target: "store",
        sort_order: 0,
        is_active: true,
      });
      onNotice({ tone: "ok", text: isEn ? "Promo banner created!" : "تم إنشاء بانر العروض بنجاح!" });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleToggle = async (b: StoreBanner) => {
    setBusy(`t-${b.id}`);
    try {
      await api.updateAdminBanner(storeId, b.id, { is_active: !b.is_active }, token);
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  const handleDelete = async (b: StoreBanner) => {
    setBusy(`d-${b.id}`);
    try {
      await api.deleteAdminBanner(storeId, b.id, token);
      onNotice({ tone: "ok", text: isEn ? "Banner deleted." : "تم حذف البانر." });
      await onRefresh();
    } catch (err) {
      onNotice({ tone: "danger", text: err instanceof ApiError ? err.message : "Error" });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      {perms.can_edit_prices && (
        <form onSubmit={(e) => void handleCreate(e)} className="fw-card space-y-4 p-5">
          <h3 className="text-sm font-extrabold text-ink">
            {isEn ? "Create Promotional Banner" : "إضافة بانر عروض جديد للمتجر"}
          </h3>

          {/* Live Preview */}
          <div
            className={`relative overflow-hidden rounded-2xl bg-gradient-to-l ${THEME_CLASSES[form.gradient_theme]} p-5 text-white`}
          >
            {form.image_url && (
              <img
                src={form.image_url}
                alt="banner preview"
                className="pointer-events-none absolute inset-0 h-full w-full object-cover opacity-30"
              />
            )}
            <div className="relative space-y-1.5">
              {form.badge_text_ar && (
                <span className="inline-block rounded-full bg-white/20 px-2.5 py-0.5 text-[11px] font-extrabold">
                  {form.badge_text_ar}
                </span>
              )}
              <h4 className="text-lg font-extrabold">
                {form.title_ar || (isEn ? "Your Offer Title" : "عنوان العرض هنا")}
              </h4>
              <p className="text-xs text-white/90">
                {form.subtitle_ar || (isEn ? "Short promo description" : "وصف مختصر يظهر للعميل في أعلى المتجر")}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-2">
            <input
              required
              value={form.title_ar}
              onChange={(e) => setForm((p) => ({ ...p, title_ar: e.target.value }))}
              placeholder={isEn ? "Title (AR) *" : "عنوان البانر (عربي) *"}
              className="min-h-10 rounded-xl border px-3"
            />
            <input
              value={form.title_en}
              onChange={(e) => setForm((p) => ({ ...p, title_en: e.target.value }))}
              placeholder={isEn ? "Title (EN)" : "عنوان البانر (إنجليزي)"}
              className="min-h-10 rounded-xl border px-3"
            />
            <input
              value={form.subtitle_ar}
              onChange={(e) => setForm((p) => ({ ...p, subtitle_ar: e.target.value }))}
              placeholder={isEn ? "Subtitle (AR)" : "وصف قصير (عربي)"}
              className="min-h-10 rounded-xl border px-3"
            />
            <input
              value={form.badge_text_ar}
              onChange={(e) => setForm((p) => ({ ...p, badge_text_ar: e.target.value }))}
              placeholder={isEn ? "Badge e.g. 20% OFF" : "شارة مثل: خصم 20%"}
              className="min-h-10 rounded-xl border px-3"
            />
            <select
              value={form.gradient_theme}
              onChange={(e) => setForm((p) => ({ ...p, gradient_theme: e.target.value as BannerTheme }))}
              className="min-h-10 rounded-xl border bg-white px-3"
            >
              <option value="brand">{isEn ? "Warm Orange" : "برتقالي فود وايز"}</option>
              <option value="emerald">{isEn ? "Fresh Emerald" : "أخضر طازج"}</option>
              <option value="navy">{isEn ? "Deep Navy" : "كحلي احترافي"}</option>
              <option value="sunset">{isEn ? "Sunset Promo" : "غروب للعروض"}</option>
            </select>
            <select
              value={form.cta_target}
              onChange={(e) => setForm((p) => ({ ...p, cta_target: e.target.value as BannerCtaTarget }))}
              className="min-h-10 rounded-xl border bg-white px-3"
            >
              <option value="store">{isEn ? "Stay in Store" : "التصفح داخل المتجر"}</option>
              <option value="recipes">{isEn ? "Open Recipes" : "فتح الوصفات"}</option>
              <option value="meal_plan">{isEn ? "Open Meal Planner" : "فتح مخطط الوجبات"}</option>
            </select>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <input
              type="file"
              accept="image/jpeg,image/png,image/webp"
              disabled={uploading}
              onChange={(e) => void handleUpload(e.target.files?.[0] ?? null)}
            />
            <input
              type="url"
              value={form.image_url}
              onChange={(e) => setForm((p) => ({ ...p, image_url: e.target.value }))}
              placeholder={isEn ? "Or paste image URL..." : "أو الصق رابط صورة https://..."}
              className="min-h-9 flex-1 rounded-xl border px-3"
            />
            <button
              type="submit"
              disabled={busy === "create" || uploading}
              className="min-h-10 rounded-xl bg-brand px-5 font-extrabold text-white disabled:opacity-50"
            >
              {busy === "create" ? "…" : isEn ? "Publish Banner" : "نشر البانر"}
            </button>
          </div>
        </form>
      )}

      <section className="fw-card space-y-3 p-5">
        <h3 className="text-sm font-extrabold text-ink">
          {isEn ? `Active & Draft Banners (${banners.length})` : `البانرات الحالية (${banners.length})`}
        </h3>
        {banners.length === 0 ? (
          <p className="text-xs text-muted">
            {isEn ? "No promo banners yet. Create one above to show at the top of the Store." : "لا توجد بانرات بعد. أضف أول بانر ليظهر فورًا في أعلى المتجر."}
          </p>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {banners.map((b) => (
              <div key={b.id} className="overflow-hidden rounded-2xl border bg-white">
                <div className={`relative bg-gradient-to-l ${THEME_CLASSES[b.gradient_theme]} p-4 text-white`}>
                  {b.image_url && (
                    <img
                      src={b.image_url}
                      alt={b.title_ar}
                      className="pointer-events-none absolute inset-0 h-full w-full object-cover opacity-30"
                    />
                  )}
                  <div className="relative">
                    {b.badge_text_ar && (
                      <span className="rounded-full bg-white/25 px-2 py-0.5 text-[10px] font-bold">
                        {pickLocalized(lang, b.badge_text_ar, b.badge_text_en)}
                      </span>
                    )}
                    <h4 className="mt-1 text-sm font-extrabold">
                      {pickLocalized(lang, b.title_ar, b.title_en)}
                    </h4>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-2 p-3 text-xs">
                  <span className={b.is_active ? "font-bold text-safe" : "text-muted"}>
                    {b.is_active ? (isEn ? "Active" : "مُفعّل") : isEn ? "Paused" : "موقوف"}
                  </span>
                  {perms.can_edit_prices && (
                    <div className="flex gap-1.5">
                      <button
                        type="button"
                        disabled={busy === `t-${b.id}`}
                        onClick={() => void handleToggle(b)}
                        className="rounded-lg border px-2.5 py-1 font-bold hover:bg-canvas"
                      >
                        {b.is_active ? (isEn ? "Pause" : "إيقاف") : isEn ? "Enable" : "تفعيل"}
                      </button>
                      <button
                        type="button"
                        disabled={busy === `d-${b.id}`}
                        onClick={() => void handleDelete(b)}
                        className="rounded-lg bg-danger-soft px-2.5 py-1 font-bold text-danger"
                      >
                        {isEn ? "Delete" : "حذف"}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
