import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type MealPlanGenerateResult,
  type MealPlanMealType,
  type SavedMealPlanSummary,
  type TargetScope,
} from "./lib/api";
import { getCuisineLabel, getUnitLabel, pickLocalized, type Lang } from "./lib/i18n";
import type { NewShoppingNeedInput } from "./ShoppingListPanel";
import {
  CheckCircleIcon,
  ChefHatIcon,
  LockIcon,
  ShoppingBagIcon,
  StoreIcon,
} from "./components/Icons";

const MEAL_TYPE_LABELS: Record<Lang, Record<MealPlanMealType, string>> = {
  ar: { breakfast: "فطار", lunch: "غداء", dinner: "عشاء", snack: "سناك" },
  en: { breakfast: "Breakfast", lunch: "Lunch", dinner: "Dinner", snack: "Snack" },
};

const LIVE_CUISINES = [
  "egyptian",
  "syrian",
  "moroccan",
  "tunisian",
  "turkish",
  "greek",
  "italian",
  "spanish",
  "mexican",
  "british",
];

export function MealPlannerPanel({
  lang,
  token,
  householdId,
  defaultBudgetEgp,
  targetScope,
  targetMemberIds,
  onAddShoppingNeeds,
  onOpenShoppingList,
  onStoreCartUpdated,
  onOpenAccount,
  scopeBar,
}: {
  lang: Lang;
  token: string | null;
  householdId: string | null;
  defaultBudgetEgp?: string | null;
  targetScope: TargetScope;
  targetMemberIds: string[];
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
  onOpenShoppingList: () => void;
  onStoreCartUpdated: (openDrawer: boolean) => void;
  onOpenAccount: () => void;
  scopeBar?: React.ReactNode;
}) {
  const isEn = lang === "en";
  const [days, setDays] = useState(3);
  const [mealsPerDay, setMealsPerDay] = useState(2);
  const [budgetInput, setBudgetInput] = useState(defaultBudgetEgp ?? "");
  const [cuisine, setCuisine] = useState("");
  const [queryText, setQueryText] = useState("");
  const [prioritizeNearExpiry, setPrioritizeNearExpiry] = useState(true);
  const [busy, setBusy] = useState(false);
  const [cartBusy, setCartBusy] = useState(false);
  const [plan, setPlan] = useState<MealPlanGenerateResult | null>(null);
  const [savedPlans, setSavedPlans] = useState<SavedMealPlanSummary[]>([]);
  const [notice, setNotice] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (defaultBudgetEgp && !budgetInput) setBudgetInput(defaultBudgetEgp);
  }, [defaultBudgetEgp]);

  useEffect(() => {
    if (!token || !householdId) {
      setSavedPlans([]);
      return;
    }
    let cancelled = false;
    api
      .mealPlans(householdId, token)
      .then((list) => {
        if (!cancelled) setSavedPlans(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [token, householdId]);

  if (!token || !householdId) {
    return (
      <div className="fw-enter mx-auto w-full max-w-2xl">
        <section className="fw-card space-y-4 p-8 text-center">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-soft text-brand">
            <LockIcon className="h-7 w-7" />
          </div>
          <h2 className="text-2xl font-extrabold text-ink">
            {isEn ? "Sign in to build your Meal Plan" : "سجّل الدخول لإنشاء خطة وجباتك"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "The Meal Planner connects directly to your household allergies, pantry expiry dates, and store pack prices."
              : "مخطط الوجبات يرتبط مباشرة بحساسيات أسرتك وتواريخ صلاحية مخزونك وأسعار العبوات في المتجر."}
          </p>
          <button
            type="button"
            onClick={onOpenAccount}
            className="min-h-12 rounded-xl bg-brand px-7 text-sm font-bold text-white shadow-sm hover:bg-brand-hover"
          >
            {isEn ? "Sign in or set up household" : "تسجيل الدخول أو إعداد الأسرة"}
          </button>
        </section>
      </div>
    );
  }

  const handleGenerate = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const generated = await api.generateMealPlan(
        householdId,
        {
          days,
          meals_per_day: mealsPerDay,
          budget_egp: budgetInput.trim() ? budgetInput.trim() : null,
          cuisine: cuisine || null,
          query_text: queryText.trim(),
          target_scope: targetScope,
          target_member_ids: targetScope === "selected_members" ? targetMemberIds : [],
          prioritize_near_expiry: prioritizeNearExpiry,
          save_plan: true,
        },
        token,
      );
      setPlan(generated);
      api
        .mealPlans(householdId, token)
        .then(setSavedPlans)
        .catch(() => undefined);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : isEn
            ? "Could not generate meal plan right now."
            : "تعذر إنشاء خطة الوجبات حاليًا. حاول مرة أخرى.",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleAddMissingToShopping = () => {
    if (!plan || plan.shopping_items.length === 0) return;
    onAddShoppingNeeds(
      plan.shopping_items.map((item) => ({
        name_ar: pickLocalized(lang, item.name_ar, item.name_en),
        quantity: item.packs_to_buy > 0 ? String(item.packs_to_buy) : item.missing_canonical_qty,
        unit_label:
          item.packs_to_buy > 0
            ? isEn
              ? "pack"
              : "عبوة"
            : getUnitLabel(item.canonical_unit, lang),
        note:
          item.pricing_status !== "unpriced"
            ? isEn
              ? `Meal plan (${item.line_pack_cost_egp} EGP)`
              : `لخطة الوجبات (${item.line_pack_cost_egp} ج.م)`
            : isEn
              ? "Meal plan (unpriced)"
              : "لخطة الوجبات (غير مسعّر)",
        source: "recipe",
        ingredient_slug: item.slug,
      })),
    );
    setNotice({
      tone: "ok",
      text: isEn
        ? `Added ${plan.shopping_items.length} missing item(s) to your Shopping List.`
        : `تمت إضافة ${plan.shopping_items.length} نواقص إلى قائمة مشترياتك.`,
    });
  };

  const storeOfferItems =
    plan?.shopping_items.filter(
      (i) => i.selected_store_offer_id && i.store_id && i.packs_to_buy > 0,
    ) ?? [];

  const handleAddPacksToStoreCart = async () => {
    if (!plan || storeOfferItems.length === 0) return;
    setCartBusy(true);
    setError(null);
    try {
      for (const item of storeOfferItems) {
        await api.upsertCartItem(
          householdId,
          item.store_id!,
          { store_offer_id: item.selected_store_offer_id!, qty: item.packs_to_buy },
          token,
        );
      }
      setNotice({
        tone: "ok",
        text: isEn
          ? `Added ${storeOfferItems.length} store pack(s) to your cart.`
          : `تمت إضافة ${storeOfferItems.length} عبوات إلى سلة المتجر.`,
      });
      onStoreCartUpdated(true);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : isEn
            ? "Could not add packs to cart right now."
            : "تعذر إضافة العبوات للسلة الآن.",
      );
    } finally {
      setCartBusy(false);
    }
  };

  return (
    <div className="fw-enter mx-auto w-full max-w-5xl space-y-6">
      {scopeBar}

      {/* Planner Controls */}
      <section className="fw-card space-y-5 p-5 sm:p-7">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
            <ChefHatIcon className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-2xl font-extrabold text-ink">
              {isEn ? "Smart Meal & Budget Planner" : "خطتي الذكية وميزانية العبوات"}
            </h2>
            <p className="text-sm text-muted">
              {isEn
                ? "Allergy-safe plan over 160 real recipes comparing actual pack purchase cost vs. recipe consumption cost."
                : "خطة آمنة من الـ 160 وصفة مع مقارنة دقيقة بين تكلفة شراء العبوات الفعلية وتكلفة الاستهلاك."}
            </p>
          </div>
        </div>

        <form onSubmit={(e) => void handleGenerate(e)} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1">
              <label className="block text-xs font-bold">{isEn ? "Days" : "عدد الأيام"}</label>
              <select
                className="min-h-11 w-full rounded-xl border bg-white px-3 text-sm font-semibold"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
              >
                {[1, 3, 5, 7].map((d) => (
                  <option key={d} value={d}>
                    {isEn ? `${d} day(s)` : `${d} ${d === 1 ? "يوم" : "أيام"}`}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <label className="block text-xs font-bold">{isEn ? "Meals / day" : "وجبات يوميًا"}</label>
              <select
                className="min-h-11 w-full rounded-xl border bg-white px-3 text-sm font-semibold"
                value={mealsPerDay}
                onChange={(e) => setMealsPerDay(Number(e.target.value))}
              >
                {[1, 2, 3].map((m) => (
                  <option key={m} value={m}>
                    {isEn ? `${m} meal(s)` : `${m} ${m === 1 ? "وجبة" : "وجبات"}`}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <label className="block text-xs font-bold">
                {isEn ? "Budget (EGP — optional)" : "الميزانية (ج.م — اختياري)"}
              </label>
              <input
                type="number"
                min={0}
                step="10"
                placeholder={isEn ? "e.g. 500" : "مثال: 500"}
                className="min-h-11 w-full rounded-xl border bg-white px-3 text-sm"
                value={budgetInput}
                onChange={(e) => setBudgetInput(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <label className="block text-xs font-bold">{isEn ? "Cuisine" : "المطبخ"}</label>
              <select
                className="min-h-11 w-full rounded-xl border bg-white px-3 text-sm font-semibold"
                value={cuisine}
                onChange={(e) => setCuisine(e.target.value)}
              >
                <option value="">{isEn ? "All cuisines (160 recipes)" : "كل المطابخ (160 وصفة)"}</option>
                {LIVE_CUISINES.map((c) => (
                  <option key={c} value={c}>
                    {getCuisineLabel(c, lang)}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <input
              className="min-h-11 min-w-0 flex-1 rounded-xl border bg-canvas/50 px-4 text-sm focus:bg-white"
              placeholder={
                isEn
                  ? "Optional focus (e.g. chicken, quick lunch, pasta)..."
                  : "تفضيل اختياري (مثال: دجاج، غداء سريع، مكرونة)..."
              }
              value={queryText}
              onChange={(e) => setQueryText(e.target.value)}
            />
            <label className="flex cursor-pointer items-center gap-2 rounded-xl border bg-safe-soft/50 px-3.5 py-2.5 text-xs font-bold text-safe">
              <input
                type="checkbox"
                checked={prioritizeNearExpiry}
                onChange={(e) => setPrioritizeNearExpiry(e.target.checked)}
                className="h-4 w-4 accent-safe"
              />
              <span>{isEn ? "Use near-expiry first" : "أولوية لقريب الانتهاء"}</span>
            </label>
            <button
              type="submit"
              disabled={busy}
              className="min-h-11 shrink-0 rounded-xl bg-brand px-6 text-sm font-extrabold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
            >
              {busy
                ? isEn
                  ? "Planning..."
                  : "جاري التخطيط..."
                : isEn
                  ? "Generate plan"
                  : "أنشئ خطتي"}
            </button>
          </div>
        </form>
      </section>

      {error && (
        <div className="rounded-2xl border border-danger/25 bg-danger-soft px-4 py-3 text-sm font-semibold text-danger">
          {error}
        </div>
      )}

      {notice && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-safe/25 bg-safe-soft px-4 py-3 text-sm font-semibold text-safe">
          <span>{notice.text}</span>
          <button type="button" onClick={onOpenShoppingList} className="text-xs font-bold underline">
            {isEn ? "Open Shopping List" : "افتح مشترياتي"}
          </button>
        </div>
      )}

      {plan && (
        <div className="space-y-6">
          {/* Summary & Dual Cost Cards */}
          <section className="fw-card space-y-5 p-5 sm:p-7">
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-lg font-extrabold text-ink">{plan.title}</h3>
                <span className="rounded-full bg-surface-subtle px-3 py-1 text-[11px] font-bold text-muted">
                  {plan.start_date} → {plan.end_date}
                </span>
              </div>
              <p className="text-sm leading-relaxed text-ink">
                {isEn ? plan.summary_en : plan.summary_ar}
              </p>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className={`rounded-2xl border p-4 ${plan.budget_exceeded ? "border-danger/35 bg-danger-soft/60" : "border-brand/25 bg-brand-soft/60"}`}>
                <p className="text-xs font-bold text-muted">
                  {isEn ? "Actual Pack Purchase Cost" : "تكلفة شراء العبوات الفعلية"}
                </p>
                <p className={`mt-1 text-2xl font-extrabold ${plan.budget_exceeded ? "text-danger" : "text-brand"}`}>
                  {plan.estimated_pack_cost_egp} {isEn ? "EGP" : "ج.م"}
                </p>
                {plan.budget_exceeded && (
                  <p className="mt-1 text-[11px] font-bold text-danger">
                    {isEn ? `Over budget by ${plan.budget_gap_egp} EGP` : `تتجاوز الميزانية بـ ${plan.budget_gap_egp} ج.م`}
                  </p>
                )}
              </div>

              <div className="rounded-2xl border border-safe/25 bg-safe-soft/55 p-4">
                <p className="text-xs font-bold text-muted">
                  {isEn ? "Recipe Consumption Cost" : "تكلفة استهلاك الوصفات"}
                </p>
                <p className="mt-1 text-2xl font-extrabold text-safe">
                  {plan.estimated_consumption_cost_egp} {isEn ? "EGP" : "ج.م"}
                </p>
                <p className="mt-1 text-[11px] text-muted">
                  {isEn ? "Exact used portion only" : "قيمة الكمية المستخدمة فقط"}
                </p>
              </div>

              <div className="rounded-2xl border bg-canvas p-4">
                <p className="text-xs font-bold text-muted">
                  {isEn ? "Allergy Protection" : "حماية الحساسية"}
                </p>
                <p className="mt-1 text-base font-extrabold text-ink">
                  {plan.active_allergens.length > 0
                    ? `${plan.active_allergens.length} ${isEn ? "active rule(s)" : "قيود مفعّلة"}`
                    : isEn
                      ? "No rules saved"
                      : "لا توجد قيود مسجلة"}
                </p>
                <p className="mt-1 text-[11px] text-muted">
                  {plan.items.length} {isEn ? "scheduled meals" : "وجبات مجدولة"}
                </p>
              </div>
            </div>

            {plan.use_it_first_items.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-safe/30 bg-safe-soft px-4 py-3 text-xs">
                <strong className="text-safe">
                  {isEn ? "Use It Before You Lose It:" : "أنقذ قبل الانتهاء:"}
                </strong>
                {plan.use_it_first_items.map((u) => (
                  <span key={u.ingredient_slug} className="rounded-full bg-white px-2.5 py-0.5 font-bold text-safe">
                    {pickLocalized(lang, u.name_ar, u.name_en)}
                    {u.days_until_expiry !== null ? ` (${u.days_until_expiry}d)` : ""}
                  </span>
                ))}
              </div>
            )}

            {(plan.unpriced_ingredients.length > 0 || plan.unverified_ingredients.length > 0) && (
              <div className="space-y-1.5 rounded-2xl border border-brand/20 bg-brand-soft/40 px-4 py-3 text-xs text-ink">
                {plan.unpriced_ingredients.length > 0 && (
                  <p>
                    <strong>{isEn ? "Unpriced in store (excluded from total):" : "غير مسعّر في المتجر (لم يُخَمَّن سعره):"}</strong>{" "}
                    {plan.unpriced_ingredients.slice(0, 10).join(isEn ? ", " : "، ")}
                    {plan.unpriced_ingredients.length > 10 ? ` (+${plan.unpriced_ingredients.length - 10})` : ""}
                  </p>
                )}
                {plan.unverified_ingredients.length > 0 && (
                  <p>
                    <strong>{isEn ? "Unverified household measures (no guessed grams):" : "وحدات منزلية غير موثقة (بلا تخمين أوزان):"}</strong>{" "}
                    {plan.unverified_ingredients.slice(0, 10).join(isEn ? ", " : "، ")}
                    {plan.unverified_ingredients.length > 10 ? ` (+${plan.unverified_ingredients.length - 10})` : ""}
                  </p>
                )}
              </div>
            )}
          </section>

          {/* Scheduled Meals Grid */}
          {plan.items.length > 0 && (
            <section className="space-y-3">
              <h3 className="px-1 text-lg font-extrabold text-ink">
                {isEn ? "Scheduled Meals" : "جدول الوجبات"}
              </h3>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {plan.items.map((item, idx) => (
                  <article key={`${item.recipe_id}-${idx}`} className="fw-card overflow-hidden">
                    {item.image_url && (
                      <img
                        src={item.image_url}
                        alt={pickLocalized(lang, item.title_ar, item.title_en)}
                        className="h-40 w-full object-cover"
                        loading="lazy"
                      />
                    )}
                    <div className="space-y-2 p-4">
                      <div className="flex items-center justify-between gap-2 text-[11px] font-bold">
                        <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-brand">
                          {MEAL_TYPE_LABELS[lang][item.meal_type]}
                        </span>
                        <span className="text-muted">{item.planned_date}</span>
                      </div>
                      <h4 className="line-clamp-2 text-sm font-extrabold text-ink">
                        {pickLocalized(lang, item.title_ar, item.title_en)}
                      </h4>
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
                        {item.cuisine && <span>{getCuisineLabel(item.cuisine, lang)}</span>}
                        <span>· {item.servings} {isEn ? "servings" : "حصص"}</span>
                      </div>
                      {item.explanation_ar && (
                        <p className="text-xs text-muted">{item.explanation_ar}</p>
                      )}
                      {item.source_url && (
                        <a
                          href={item.source_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-block text-xs font-bold text-brand hover:underline"
                        >
                          {isEn ? "Source recipe ↗" : "المصدر الموثق ↗"}
                        </a>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          )}

          {/* Missing Ingredients & Pack Shopping Breakdown */}
          {plan.shopping_items.length > 0 && (
            <section className="fw-card space-y-4 p-5 sm:p-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-lg font-extrabold text-ink">
                  {isEn
                    ? `Missing Ingredients & Packs (${plan.shopping_items.length})`
                    : `النواقص وتكلفة العبوات (${plan.shopping_items.length})`}
                </h3>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={handleAddMissingToShopping}
                    className="inline-flex min-h-10 items-center gap-1.5 rounded-xl border border-brand bg-brand-soft px-4 text-xs font-bold text-brand hover:bg-brand hover:text-white"
                  >
                    <ShoppingBagIcon className="h-4 w-4" />
                    <span>{isEn ? "Add missing to Shopping" : "أضف النواقص لمشترياتي"}</span>
                  </button>
                  {storeOfferItems.length > 0 && (
                    <button
                      type="button"
                      disabled={cartBusy}
                      onClick={() => void handleAddPacksToStoreCart()}
                      className="inline-flex min-h-10 items-center gap-1.5 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                    >
                      <StoreIcon className="h-4 w-4" />
                      <span>
                        {isEn
                          ? `Add ${storeOfferItems.length} pack(s) to Cart`
                          : `أضف ${storeOfferItems.length} عبوات للسلة`}
                      </span>
                    </button>
                  )}
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full min-w-[34rem] text-xs">
                  <thead>
                    <tr className="border-b text-start text-muted">
                      <th className="py-2 text-start font-bold">{isEn ? "Ingredient" : "المكوّن"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Missing" : "الناقص"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Packs" : "العبوات"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Pack Cost" : "سعر العبوة"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Used Cost" : "الاستهلاك"}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {plan.shopping_items.map((item) => (
                      <tr key={item.ingredient_id}>
                        <td className="py-2.5 font-bold text-ink">
                          {pickLocalized(lang, item.name_ar, item.name_en)}
                          {item.selected_product_name_ar && (
                            <span className="block text-[11px] font-normal text-muted">
                              {pickLocalized(lang, item.selected_product_name_ar, item.selected_product_name_en)}
                            </span>
                          )}
                        </td>
                        <td className="py-2.5">
                          {item.missing_canonical_qty} {getUnitLabel(item.canonical_unit, lang)}
                        </td>
                        <td className="py-2.5">
                          {item.pricing_status === "unpriced"
                            ? isEn ? "Unpriced" : "غير مسعّر"
                            : item.packs_to_buy}
                        </td>
                        <td className="py-2.5 font-bold text-brand">
                          {item.pricing_status === "unpriced" ? "—" : `${item.line_pack_cost_egp} ${isEn ? "EGP" : "ج.م"}`}
                        </td>
                        <td className="py-2.5 text-safe font-semibold">
                          {item.pricing_status === "unpriced" ? "—" : `${item.line_consumption_cost_egp} ${isEn ? "EGP" : "ج.م"}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      )}

      {/* Saved Meal Plans History */}
      {savedPlans.length > 0 && (
        <section className="fw-card space-y-3 p-5 sm:p-6">
          <h3 className="flex items-center gap-2 text-base font-extrabold text-ink">
            <CheckCircleIcon className="h-4.5 w-4.5 text-safe" />
            <span>{isEn ? `Saved Plans (${savedPlans.length})` : `خططك المحفوظة (${savedPlans.length})`}</span>
          </h3>
          <div className="space-y-2.5">
            {savedPlans.map((sp) => (
              <article key={sp.id} className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border bg-canvas/55 px-4 py-3 text-xs">
                <div>
                  <p className="font-extrabold text-ink">{sp.title}</p>
                  <p className="text-muted">
                    {sp.start_date} → {sp.end_date} · {sp.items.length} {isEn ? "meals" : "وجبات"}
                  </p>
                </div>
                <div className="text-end">
                  <p className="font-extrabold text-brand">
                    {sp.estimated_pack_cost_egp} {isEn ? "EGP pack" : "ج.م عبوات"}
                  </p>
                  <p className="text-[11px] text-safe">
                    {sp.estimated_consumption_cost_egp} {isEn ? "EGP used" : "ج.م استهلاك"}
                  </p>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
