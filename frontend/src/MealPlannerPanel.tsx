import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type MealPlanGenerateResult,
  type MealPlanItemOut,
  type MealPlanMealType,
  type PricingStatus,
  type RecipeHit,
  type SavedMealPlanSummary,
  type TargetScope,
} from "./lib/api";
import { getCuisineLabel, getUnitLabel, pickLocalized, type Lang } from "./lib/i18n";
import type { NewShoppingNeedInput } from "./ShoppingListPanel";
import { useArabicVoiceInput } from "./lib/voiceAndShoppingNlp";
import {
  CheckCircleIcon,
  ChefHatIcon,
  CloseIcon,
  InlineVoiceMicButton,
  LockIcon,
  PlusIcon,
  SearchIcon,
  ShoppingBagIcon,
  StoreIcon,
  TrashIcon,
} from "./components/Icons";

const MEAL_TYPE_LABELS: Record<Lang, Record<MealPlanMealType, string>> = {
  ar: { breakfast: "فطار", lunch: "غداء", dinner: "عشاء", snack: "سناك" },
  en: { breakfast: "Breakfast", lunch: "Lunch", dinner: "Dinner", snack: "Snack" },
};

const PRICING_BADGE_LABELS: Record<Lang, Record<PricingStatus, string>> = {
  ar: {
    store_offer: "سعر المتجر",
    catalog_price: "سعر مرجعي",
    user_market: "سعرك من السوق",
    unpriced: "غير مسعّر",
  },
  en: {
    store_offer: "Store",
    catalog_price: "Catalog",
    user_market: "Your price",
    unpriced: "Unpriced",
  },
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

const PLAN_PRESETS: {
  id: string;
  labelAr: string;
  labelEn: string;
  cuisine: string;
  queryText: string;
  nearExpiry: boolean;
}[] = [
  {
    id: "budget",
    labelAr: "اقتصادي",
    labelEn: "Budget",
    cuisine: "",
    queryText: "وجبة اقتصادية سهلة",
    nearExpiry: true,
  },
  {
    id: "egyptian",
    labelAr: "مصري بيتي",
    labelEn: "Egyptian Home",
    cuisine: "egyptian",
    queryText: "",
    nearExpiry: true,
  },
  {
    id: "quick",
    labelAr: "سريع",
    labelEn: "Quick",
    cuisine: "",
    queryText: "سريع التحضير",
    nearExpiry: false,
  },
  {
    id: "protein",
    labelAr: "عالي البروتين",
    labelEn: "High Protein",
    cuisine: "",
    queryText: "دجاج لحم بروتين",
    nearExpiry: false,
  },
  {
    id: "rescue",
    labelAr: "إنقاذ المخزون",
    labelEn: "Rescue Pantry",
    cuisine: "",
    queryText: "",
    nearExpiry: true,
  },
];

type PickerMode =
  | { kind: "add" }
  | { kind: "swap"; item: MealPlanItemOut };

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
  const [planBusy, setPlanBusy] = useState<string | null>(null);
  const [cartBusy, setCartBusy] = useState(false);
  const [plan, setPlan] = useState<MealPlanGenerateResult | null>(null);
  const [savedPlans, setSavedPlans] = useState<SavedMealPlanSummary[]>([]);
  const [notice, setNotice] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Plan header edit state
  const [editingHeader, setEditingHeader] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editBudget, setEditBudget] = useState("");

  // Editable market prices & pack counts state keyed by shopping_item.id
  const [priceDrafts, setPriceDrafts] = useState<
    Record<string, { packs: string; price: string }>
  >({});
  const [savingPriceId, setSavingPriceId] = useState<string | null>(null);

  // Recipe picker modal (add / swap)
  const [pickerMode, setPickerMode] = useState<PickerMode | null>(null);
  const [pickerQuery, setPickerQuery] = useState("");
  const [pickerResults, setPickerResults] = useState<RecipeHit[]>([]);
  const [pickerBusy, setPickerBusy] = useState(false);
  const [pickerDate, setPickerDate] = useState("");
  const [pickerMealType, setPickerMealType] = useState<MealPlanMealType>("lunch");
  const [pickerServings, setPickerServings] = useState(2);

  useEffect(() => {
    if (defaultBudgetEgp && !budgetInput) setBudgetInput(defaultBudgetEgp);
  }, [defaultBudgetEgp]);

  const refreshSavedPlans = () => {
    if (!token || !householdId) {
      setSavedPlans([]);
      return;
    }
    api
      .mealPlans(householdId, token)
      .then(setSavedPlans)
      .catch(() => undefined);
  };

  useEffect(() => {
    if (!token || !householdId) {
      setSavedPlans([]);
      return;
    }
    refreshSavedPlans();
  }, [token, householdId]);

  // Sync local market price drafts whenever `plan` changes
  useEffect(() => {
    if (!plan) {
      setPriceDrafts({});
      return;
    }
    const next: Record<string, { packs: string; price: string }> = {};
    for (const sItem of plan.shopping_items) {
      if (!sItem.id) continue;
      next[sItem.id] = {
        packs: sItem.packs_to_buy > 0 ? String(sItem.packs_to_buy) : "1",
        price: Number(sItem.unit_pack_price_egp) > 0 ? String(sItem.unit_pack_price_egp) : "",
      };
    }
    setPriceDrafts(next);
    setEditTitle(plan.title);
    setEditBudget(plan.budget_egp ?? "");
  }, [plan]);

  const focusVoice = useArabicVoiceInput((transcript) => {
    setQueryText(transcript.trim());
  }, token);

  const searchPickerRecipes = async (qText: string) => {
    if (!token || !householdId) return;
    setPickerBusy(true);
    try {
      const res = await api.searchRecipes(qText.trim(), householdId, token, {
        topK: 40,
        ...(targetScope === "selected_members" && targetMemberIds.length > 0
          ? { targetScope, targetMemberIds }
          : {}),
      });
      setPickerResults(res.recipes);
    } catch {
      setError(isEn ? "Could not load safe recipes." : "تعذر تحميل الوصفات الآمنة حاليًا.");
    } finally {
      setPickerBusy(false);
    }
  };

  const pickerVoice = useArabicVoiceInput((transcript) => {
    setPickerQuery(transcript.trim());
    void searchPickerRecipes(transcript.trim());
  }, token);

  if (!token || !householdId) {
    return (
      <div className="fw-enter mx-auto w-full max-w-2xl">
        <section className="fw-card space-y-4 p-8 text-center">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-soft text-brand">
            <LockIcon className="h-7 w-7" />
          </div>
          <h2 className="text-2xl font-extrabold text-ink">
            {isEn ? "Sign in to build your Meal Plan" : "سجّل الدخول لإنشاء وتخصيص خطتك"}
          </h2>
          <p className="text-sm text-muted">
            {isEn
              ? "The Meal Planner connects directly to your household allergies, pantry expiry dates, and custom local market prices."
              : "مخطط الوجبات يرتبط مباشرة بحساسيات أسرتك وصلاحية مخزونك وأسعار السوق الخاصة بك مع إمكانية التعديل والحذف."}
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
    setEditingHeader(false);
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
      refreshSavedPlans();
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

  const handleOpenSavedPlan = async (planId: string) => {
    setPlanBusy(`open-${planId}`);
    setError(null);
    setNotice(null);
    setEditingHeader(false);
    try {
      const loaded = await api.getMealPlan(householdId, planId, token);
      setPlan(loaded);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not open plan." : "تعذر فتح الخطة.");
    } finally {
      setPlanBusy(null);
    }
  };

  const handleDeletePlan = async (planId: string) => {
    if (!window.confirm(isEn ? "Delete this saved meal plan?" : "هل تريد حذف هذه الخطة بالكامل؟")) return;
    setPlanBusy(`del-${planId}`);
    setError(null);
    setNotice(null);
    try {
      await api.deleteMealPlan(householdId, planId, token);
      if (plan?.plan_id === planId) setPlan(null);
      setSavedPlans((prev) => prev.filter((p) => p.id !== planId));
      setNotice({ tone: "ok", text: isEn ? "Meal plan deleted." : "تم حذف الخطة." });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not delete plan." : "تعذر حذف الخطة.");
    } finally {
      setPlanBusy(null);
    }
  };

  const handleSaveHeader = async (event: FormEvent) => {
    event.preventDefault();
    if (!plan?.plan_id || !editTitle.trim()) return;
    setPlanBusy("header");
    setError(null);
    try {
      const updated = await api.updateMealPlan(
        householdId,
        plan.plan_id,
        {
          title: editTitle.trim(),
          budget_egp: editBudget.trim() ? editBudget.trim() : null,
        },
        token,
      );
      setPlan(updated);
      setEditingHeader(false);
      refreshSavedPlans();
      setNotice({ tone: "ok", text: isEn ? "Plan updated." : "تم تحديث بيانات الخطة." });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not update plan." : "تعذر تحديث الخطة.");
    } finally {
      setPlanBusy(null);
    }
  };

  const handleToggleCooked = async (item: MealPlanItemOut) => {
    if (!plan?.plan_id || !item.id) return;
    setPlanBusy(`item-${item.id}`);
    setError(null);
    try {
      const updated = await api.updateMealPlanItem(
        householdId,
        plan.plan_id,
        item.id,
        { is_cooked: !item.is_cooked },
        token,
      );
      setPlan(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not update meal." : "تعذر تحديث حالة الوجبة.");
    } finally {
      setPlanBusy(null);
    }
  };

  const handleChangeServings = async (item: MealPlanItemOut, delta: number) => {
    if (!plan?.plan_id || !item.id) return;
    const nextServings = Math.max(1, Math.min(20, item.servings + delta));
    if (nextServings === item.servings) return;
    setPlanBusy(`item-${item.id}`);
    setError(null);
    try {
      const updated = await api.updateMealPlanItem(
        householdId,
        plan.plan_id,
        item.id,
        { servings: nextServings },
        token,
      );
      setPlan(updated);
      refreshSavedPlans();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not change servings." : "تعذر تعديل عدد الحصص.");
    } finally {
      setPlanBusy(null);
    }
  };

  const handleDeleteMealItem = async (item: MealPlanItemOut) => {
    if (!plan?.plan_id || !item.id) return;
    setPlanBusy(`item-${item.id}`);
    setError(null);
    try {
      const updated = await api.deleteMealPlanItem(householdId, plan.plan_id, item.id, token);
      setPlan(updated);
      refreshSavedPlans();
      setNotice({ tone: "ok", text: isEn ? "Meal removed and costs recalculated." : "تم حذف الوجبة وإعادة حساب النواقص والتكلفة." });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not remove meal." : "تعذر حذف الوجبة.");
    } finally {
      setPlanBusy(null);
    }
  };

  const openPickerForAdd = () => {
    if (!plan) return;
    setPickerMode({ kind: "add" });
    setPickerDate(plan.start_date);
    setPickerMealType("lunch");
    setPickerServings(plan.servings || 2);
    setPickerQuery("");
    void searchPickerRecipes("");
  };

  const openPickerForSwap = (item: MealPlanItemOut) => {
    setPickerMode({ kind: "swap", item });
    setPickerDate(item.planned_date);
    setPickerMealType(item.meal_type);
    setPickerServings(item.servings);
    setPickerQuery("");
    void searchPickerRecipes("");
  };

  const handlePickRecipe = async (recipe: RecipeHit) => {
    if (!plan?.plan_id || !pickerMode) return;
    setPickerBusy(true);
    setError(null);
    try {
      const updated =
        pickerMode.kind === "add"
          ? await api.addMealPlanItem(
              householdId,
              plan.plan_id,
              {
                recipe_id: recipe.recipe_id,
                planned_date: pickerDate || plan.start_date,
                meal_type: pickerMealType,
                servings: pickerServings,
              },
              token,
            )
          : await api.updateMealPlanItem(
              householdId,
              plan.plan_id,
              pickerMode.item.id!,
              { recipe_id: recipe.recipe_id },
              token,
            );
      setPlan(updated);
      setPickerMode(null);
      refreshSavedPlans();
      setNotice({
        tone: "ok",
        text:
          pickerMode.kind === "add"
            ? isEn
              ? "Meal added and shopping totals updated."
              : "تمت إضافة الوجبة وإعادة حساب النواقص."
            : isEn
              ? "Meal swapped and shopping totals updated."
              : "تم تبديل الوجبة وإعادة حساب النواقص.",
      });
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : isEn
            ? "Could not save meal selection."
            : "تعذر حفظ الوجبة المختارة.",
      );
    } finally {
      setPickerBusy(false);
    }
  };

  const handleSaveMarketPrice = async (shoppingItemId: string) => {
    if (!plan?.plan_id) return;
    const draft = priceDrafts[shoppingItemId];
    if (!draft) return;
    const packs = Number.parseInt(draft.packs, 10);
    const priceNum = Number.parseFloat(draft.price);
    if (!Number.isFinite(packs) || packs < 0 || !Number.isFinite(priceNum) || priceNum < 0) {
      setError(isEn ? "Enter valid non-negative packs and price." : "أدخل عدد عبوات وسعرًا صحيحًا (أكبر من أو يساوي صفر).");
      return;
    }

    setSavingPriceId(shoppingItemId);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.updateMealPlanShoppingItemPrice(
        householdId,
        plan.plan_id,
        shoppingItemId,
        {
          packs_to_buy: packs,
          unit_pack_price_egp: priceNum.toFixed(2),
          save_to_household_prices: true,
        },
        token,
      );
      setPlan(updated);
      refreshSavedPlans();
      setNotice({
        tone: "ok",
        text: isEn
          ? "Saved market price & remembered it for future plans."
          : "تم حفظ سعر السوق وعدد العبوات وحُفظ في دفتر أسعارك للخطط القادمة.",
      });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : isEn ? "Could not save price." : "تعذر حفظ السعر حاليًا.");
    } finally {
      setSavingPriceId(null);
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
              {isEn ? "Smart Meal & Budget Planner" : "خطتي الذكية وميزانية السوق"}
            </h2>
            <p className="text-sm text-muted">
              {isEn
                ? "Generate a safe plan, swap or delete any meal, and enter your real local market pack prices."
                : "أنشئ خطة آمنة، بدّل أو احذف أي وجبة، وأدخل أسعار السوق الحقيقية وعدد العبوات بحرية."}
            </p>
          </div>
        </div>

        {/* Quick 1-click Practical Presets */}
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-bold text-muted">{isEn ? "Quick presets:" : "قوالب سريعة:"}</span>
          {PLAN_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              onClick={() => {
                setCuisine(preset.cuisine);
                setQueryText(preset.queryText);
                setPrioritizeNearExpiry(preset.nearExpiry);
              }}
              className="rounded-full border border-brand/25 bg-brand-soft/60 px-3.5 py-1.5 text-xs font-bold text-ink hover:border-brand hover:bg-brand hover:text-white"
            >
              {isEn ? preset.labelEn : preset.labelAr}
            </button>
          ))}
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
            <div className="fw-search-shell flex min-w-0 flex-1 items-center gap-1 rounded-xl p-1">
              <input
                className="fw-bare-input min-h-9 min-w-0 flex-1 px-3 text-sm text-ink placeholder:text-muted/80"
                placeholder={
                  isEn
                    ? "Optional focus (e.g. chicken, quick lunch, pasta)..."
                    : "تفضيل اختياري (مثال: دجاج، غداء سريع، مكرونة)..."
                }
                value={
                  (focusVoice.listening || focusVoice.transcribing) && focusVoice.interimText
                    ? focusVoice.interimText
                    : queryText
                }
                readOnly={focusVoice.listening || focusVoice.transcribing}
                onChange={(e) => setQueryText(e.target.value)}
              />
              <InlineVoiceMicButton
                listening={focusVoice.listening}
                transcribing={focusVoice.transcribing}
                disabled={busy}
                onClick={focusVoice.toggleListening}
              />
            </div>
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
              disabled={busy || focusVoice.listening || focusVoice.transcribing}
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
          {focusVoice.voiceError && (
            <div className="rounded-xl border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs font-semibold text-danger">
              {focusVoice.voiceError}
            </div>
          )}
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
          {/* Summary, Editable Title/Budget & Dual Cost Cards */}
          <section className="fw-card space-y-5 p-5 sm:p-7">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-lg font-extrabold text-ink">{plan.title}</h3>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full bg-surface-subtle px-3 py-1 text-[11px] font-bold text-muted">
                    {plan.start_date} → {plan.end_date}
                  </span>
                  {plan.plan_id && (
                    <>
                      <button
                        type="button"
                        onClick={() => setEditingHeader((v) => !v)}
                        className="rounded-xl border px-3 py-1 text-xs font-bold text-ink hover:border-brand hover:text-brand"
                      >
                        {isEn ? "Rename / Budget" : "تعديل الاسم/الميزانية"}
                      </button>
                      <button
                        type="button"
                        disabled={planBusy !== null}
                        onClick={() => void handleDeletePlan(plan.plan_id!)}
                        className="inline-flex items-center gap-1 rounded-xl border border-danger/30 px-3 py-1 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-50"
                      >
                        <TrashIcon className="h-3.5 w-3.5" />
                        <span>{isEn ? "Delete plan" : "حذف الخطة"}</span>
                      </button>
                    </>
                  )}
                </div>
              </div>

              {editingHeader && plan.plan_id && (
                <form
                  onSubmit={(e) => void handleSaveHeader(e)}
                  className="grid grid-cols-1 gap-2 rounded-2xl border bg-canvas p-3 sm:grid-cols-[1fr_10rem_auto]"
                >
                  <input
                    required
                    className="min-h-10 rounded-xl border bg-white px-3 text-sm font-semibold"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    placeholder={isEn ? "Plan title" : "اسم الخطة"}
                  />
                  <input
                    type="number"
                    min={0}
                    step="1"
                    className="min-h-10 rounded-xl border bg-white px-3 text-sm"
                    value={editBudget}
                    onChange={(e) => setEditBudget(e.target.value)}
                    placeholder={isEn ? "Budget (EGP)" : "الميزانية (ج.م)"}
                  />
                  <button
                    type="submit"
                    disabled={planBusy === "header"}
                    className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                  >
                    {isEn ? "Save" : "حفظ التعديلات"}
                  </button>
                </form>
              )}

              <p className="text-sm leading-relaxed text-ink">
                {isEn ? plan.summary_en : plan.summary_ar}
              </p>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div
                className={`rounded-2xl border p-4 ${
                  plan.budget_exceeded
                    ? "border-danger/35 bg-danger-soft/60"
                    : "border-brand/25 bg-brand-soft/60"
                }`}
              >
                <p className="text-xs font-bold text-muted">
                  {isEn ? "Actual Pack Purchase Cost" : "تكلفة شراء العبوات الفعلية"}
                </p>
                <p
                  className={`mt-1 text-2xl font-extrabold ${
                    plan.budget_exceeded ? "text-danger" : "text-brand"
                  }`}
                >
                  {plan.estimated_pack_cost_egp} {isEn ? "EGP" : "ج.م"}
                </p>
                {plan.budget_exceeded && (
                  <p className="mt-1 text-[11px] font-bold text-danger">
                    {isEn
                      ? `Over budget by ${plan.budget_gap_egp} EGP`
                      : `تتجاوز الميزانية بـ ${plan.budget_gap_egp} ج.م`}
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
                      ? "Household safe check"
                      : "فلترة حساسية الأسرة"}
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
                  <span
                    key={u.ingredient_slug}
                    className="rounded-full bg-white px-2.5 py-0.5 font-bold text-safe"
                  >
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
                    <strong>
                      {isEn
                        ? "Unpriced items (enter your real market price below):"
                        : "غير مسعّر (أدخل سعر السوق الحقيقي في الجدول بالأسفل):"}
                    </strong>{" "}
                    {plan.unpriced_ingredients.slice(0, 10).join(isEn ? ", " : "، ")}
                    {plan.unpriced_ingredients.length > 10
                      ? ` (+${plan.unpriced_ingredients.length - 10})`
                      : ""}
                  </p>
                )}
                {plan.unverified_ingredients.length > 0 && (
                  <p>
                    <strong>
                      {isEn
                        ? "Unverified household measures (no guessed grams):"
                        : "وحدات منزلية غير موثقة (بلا تخمين أوزان):"}
                    </strong>{" "}
                    {plan.unverified_ingredients.slice(0, 10).join(isEn ? ", " : "، ")}
                    {plan.unverified_ingredients.length > 10
                      ? ` (+${plan.unverified_ingredients.length - 10})`
                      : ""}
                  </p>
                )}
              </div>
            )}
          </section>

          {/* Scheduled Meals Grid with Full Customization */}
          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 px-1">
              <h3 className="text-lg font-extrabold text-ink">
                {isEn ? "Scheduled Meals" : "جدول الوجبات"} ({plan.items.length})
              </h3>
              {plan.plan_id && (
                <button
                  type="button"
                  onClick={openPickerForAdd}
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
                >
                  <PlusIcon className="h-3.5 w-3.5" />
                  <span>{isEn ? "Add meal" : "إضافة وجبة"}</span>
                </button>
              )}
            </div>

            {plan.items.length === 0 ? (
              <div className="fw-card p-8 text-center text-sm text-muted">
                {isEn ? "No meals in this plan yet." : "لا توجد وجبات في هذه الخطة حاليًا."}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {plan.items.map((item, idx) => {
                  const itemBusy = Boolean(item.id && planBusy === `item-${item.id}`);
                  return (
                    <article
                      key={item.id ?? `${item.recipe_id}-${idx}`}
                      className={`fw-card overflow-hidden transition-opacity ${
                        item.is_cooked ? "ring-1 ring-safe/40" : ""
                      }`}
                    >
                      {item.image_url && (
                        <img
                          src={item.image_url}
                          alt={pickLocalized(lang, item.title_ar, item.title_en)}
                          className="h-40 w-full object-cover"
                          loading="lazy"
                        />
                      )}
                      <div className="space-y-2.5 p-4">
                        <div className="flex items-center justify-between gap-2 text-[11px] font-bold">
                          <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-brand">
                            {MEAL_TYPE_LABELS[lang][item.meal_type]}
                          </span>
                          <span className="text-muted">{item.planned_date}</span>
                        </div>
                        <h4 className="line-clamp-2 text-sm font-extrabold text-ink">
                          {pickLocalized(lang, item.title_ar, item.title_en)}
                        </h4>
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
                          <span>{item.cuisine ? getCuisineLabel(item.cuisine, lang) : ""}</span>
                          {plan.plan_id && item.id ? (
                            <div className="flex items-center gap-1 rounded-lg border bg-canvas px-1 py-0.5">
                              <button
                                type="button"
                                disabled={itemBusy || item.servings <= 1}
                                onClick={() => void handleChangeServings(item, -1)}
                                className="h-5 w-5 rounded font-bold text-ink hover:bg-white disabled:opacity-40"
                              >
                                −
                              </button>
                              <span className="px-1 font-bold text-ink">
                                {item.servings} {isEn ? "srv" : "حصص"}
                              </span>
                              <button
                                type="button"
                                disabled={itemBusy || item.servings >= 20}
                                onClick={() => void handleChangeServings(item, 1)}
                                className="h-5 w-5 rounded font-bold text-ink hover:bg-white disabled:opacity-40"
                              >
                                +
                              </button>
                            </div>
                          ) : (
                            <span>
                              {item.servings} {isEn ? "servings" : "حصص"}
                            </span>
                          )}
                        </div>
                        {item.explanation_ar && (
                          <p className="text-xs text-muted">{item.explanation_ar}</p>
                        )}
                        {plan.plan_id && item.id && (
                          <div className="flex flex-wrap items-center gap-1.5 border-t pt-2.5">
                            <button
                              type="button"
                              disabled={itemBusy}
                              onClick={() => void handleToggleCooked(item)}
                              className={`inline-flex min-h-8 items-center gap-1 rounded-lg px-2.5 text-[11px] font-bold ${
                                item.is_cooked
                                  ? "bg-safe text-white"
                                  : "bg-safe-soft text-safe hover:bg-safe hover:text-white"
                              }`}
                            >
                              <CheckCircleIcon className="h-3.5 w-3.5" />
                              <span>{item.is_cooked ? (isEn ? "Cooked" : "اتطبخت") : isEn ? "Mark cooked" : "تم الطبخ"}</span>
                            </button>
                            <button
                              type="button"
                              disabled={itemBusy}
                              onClick={() => openPickerForSwap(item)}
                              className="min-h-8 rounded-lg border px-2.5 text-[11px] font-bold text-ink hover:border-brand hover:text-brand"
                            >
                              {isEn ? "Swap" : "تبديل"}
                            </button>
                            <button
                              type="button"
                              disabled={itemBusy}
                              onClick={() => void handleDeleteMealItem(item)}
                              className="ms-auto flex h-8 w-8 items-center justify-center rounded-lg border border-danger/25 text-danger hover:bg-danger-soft disabled:opacity-40"
                              aria-label={isEn ? "Delete meal" : "حذف الوجبة"}
                            >
                              <TrashIcon className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </section>

          {/* Editable Real-Market Pack Counts & Prices Table */}
          {plan.shopping_items.length > 0 && (
            <section className="fw-card space-y-4 p-5 sm:p-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-lg font-extrabold text-ink">
                    {isEn
                      ? `Missing Ingredients & Market Prices (${plan.shopping_items.length})`
                      : `النواقص وأسعار السوق والعبوات (${plan.shopping_items.length})`}
                  </h3>
                  <p className="text-xs text-muted">
                    {isEn
                      ? "Edit packs and your local market price on any row — saved to your household price book."
                      : "عدّل عدد العبوات وسعر السوق الفعلي لأي صف — تُحفظ تلقائيًا في دفتر أسعار أسرتك."}
                  </p>
                </div>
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
                <table className="w-full min-w-[46rem] text-xs">
                  <thead>
                    <tr className="border-b text-start text-muted">
                      <th className="py-2 text-start font-bold">{isEn ? "Ingredient" : "المكوّن"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Missing" : "الناقص"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Packs" : "عدد العبوات"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Unit Price (EGP)" : "سعر العبوة (ج.م)"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Pack Total" : "إجمالي العبوات"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Used Cost" : "الاستهلاك"}</th>
                      <th className="py-2 text-start font-bold">{isEn ? "Action" : "حفظ"}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {plan.shopping_items.map((item) => {
                      const canEdit = Boolean(plan.plan_id && item.id);
                      const draft = item.id ? priceDrafts[item.id] : undefined;
                      const isSaving = Boolean(item.id && savingPriceId === item.id);
                      return (
                        <tr key={item.id ?? item.ingredient_id}>
                          <td className="py-2.5 pe-2 font-bold text-ink">
                            <span>{pickLocalized(lang, item.name_ar, item.name_en)}</span>
                            <span
                              className={`ms-1.5 inline-block rounded-full px-2 py-0.5 text-[10px] font-bold ${
                                item.pricing_status === "user_market"
                                  ? "bg-safe-soft text-safe"
                                  : item.pricing_status === "store_offer"
                                    ? "bg-brand-soft text-brand"
                                    : "bg-surface-subtle text-muted"
                              }`}
                            >
                              {PRICING_BADGE_LABELS[lang][item.pricing_status]}
                            </span>
                            {item.selected_product_name_ar && (
                              <span className="block text-[11px] font-normal text-muted">
                                {pickLocalized(lang, item.selected_product_name_ar, item.selected_product_name_en)}
                              </span>
                            )}
                          </td>
                          <td className="py-2.5 pe-2 whitespace-nowrap">
                            {item.missing_canonical_qty} {getUnitLabel(item.canonical_unit, lang)}
                          </td>
                          <td className="py-2.5 pe-2">
                            {canEdit && draft ? (
                              <input
                                type="number"
                                min={0}
                                max={999}
                                step={1}
                                aria-label={isEn ? "Packs" : "عدد العبوات"}
                                className="min-h-8 w-16 rounded-lg border bg-white px-2 text-xs font-bold"
                                value={draft.packs}
                                onChange={(e) =>
                                  setPriceDrafts((prev) => ({
                                    ...prev,
                                    [item.id!]: { ...prev[item.id!], packs: e.target.value },
                                  }))
                                }
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    e.preventDefault();
                                    void handleSaveMarketPrice(item.id!);
                                  }
                                }}
                              />
                            ) : item.pricing_status === "unpriced" ? (
                              isEn ? "Unpriced" : "غير مسعّر"
                            ) : (
                              item.packs_to_buy
                            )}
                          </td>
                          <td className="py-2.5 pe-2">
                            {canEdit && draft ? (
                              <input
                                type="number"
                                min={0}
                                step="0.5"
                                placeholder={isEn ? "0.00" : "أدخل السعر"}
                                aria-label={isEn ? "Pack price in EGP" : "سعر العبوة بالجنيه"}
                                className="min-h-8 w-24 rounded-lg border bg-white px-2 text-xs font-bold"
                                value={draft.price}
                                onChange={(e) =>
                                  setPriceDrafts((prev) => ({
                                    ...prev,
                                    [item.id!]: { ...prev[item.id!], price: e.target.value },
                                  }))
                                }
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    e.preventDefault();
                                    void handleSaveMarketPrice(item.id!);
                                  }
                                }}
                              />
                            ) : item.pricing_status === "unpriced" ? (
                              "—"
                            ) : (
                              `${item.unit_pack_price_egp} ${isEn ? "EGP" : "ج.م"}`
                            )}
                          </td>
                          <td className="py-2.5 pe-2 font-bold text-brand whitespace-nowrap">
                            {item.pricing_status === "unpriced"
                              ? "—"
                              : `${item.line_pack_cost_egp} ${isEn ? "EGP" : "ج.م"}`}
                          </td>
                          <td className="py-2.5 pe-2 font-semibold text-safe whitespace-nowrap">
                            {item.pricing_status === "unpriced"
                              ? "—"
                              : `${item.line_consumption_cost_egp} ${isEn ? "EGP" : "ج.م"}`}
                          </td>
                          <td className="py-2.5">
                            {canEdit && (
                              <button
                                type="button"
                                disabled={isSaving}
                                onClick={() => void handleSaveMarketPrice(item.id!)}
                                className="min-h-8 rounded-lg bg-brand px-3 text-[11px] font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                              >
                                {isSaving ? "…" : isEn ? "Save" : "حفظ"}
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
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
            <span>
              {isEn ? `Saved Plans (${savedPlans.length})` : `خططك المحفوظة (${savedPlans.length})`}
            </span>
          </h3>
          <div className="space-y-2.5">
            {savedPlans.map((sp) => (
              <article
                key={sp.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border bg-canvas/55 px-4 py-3 text-xs"
              >
                <div>
                  <p className="font-extrabold text-ink">{sp.title}</p>
                  <p className="text-muted">
                    {sp.start_date} → {sp.end_date} · {sp.items.length} {isEn ? "meals" : "وجبات"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <div className="text-end">
                    <p className="font-extrabold text-brand">
                      {sp.estimated_pack_cost_egp} {isEn ? "EGP pack" : "ج.م عبوات"}
                    </p>
                    <p className="text-[11px] text-safe">
                      {sp.estimated_consumption_cost_egp} {isEn ? "EGP used" : "ج.م استهلاك"}
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={planBusy !== null}
                    onClick={() => void handleOpenSavedPlan(sp.id)}
                    className="min-h-8 rounded-lg border border-brand bg-brand-soft px-3 font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
                  >
                    {planBusy === `open-${sp.id}` ? "…" : isEn ? "Open & Edit" : "فتح وتعديل"}
                  </button>
                  <button
                    type="button"
                    disabled={planBusy !== null}
                    onClick={() => void handleDeletePlan(sp.id)}
                    className="flex h-8 w-8 items-center justify-center rounded-lg border border-danger/25 text-danger hover:bg-danger-soft disabled:opacity-50"
                    aria-label={isEn ? "Delete saved plan" : "حذف الخطة"}
                  >
                    <TrashIcon className="h-3.5 w-3.5" />
                  </button>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}

      {/* Allergy-Safe Recipe Picker Modal (Add / Swap Meal) */}
      {pickerMode && (
        <div
          className="fixed inset-0 z-50 flex items-end justify-center bg-ink/55 p-0 backdrop-blur-xs sm:items-center sm:p-6"
          role="dialog"
          aria-modal="true"
          onClick={() => setPickerMode(null)}
        >
          <div
            className="fw-modal-enter flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-t-3xl bg-white shadow-2xl sm:rounded-3xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b px-5 py-4">
              <h3 className="text-lg font-extrabold text-ink">
                {pickerMode.kind === "add"
                  ? isEn
                    ? "Add safe meal to plan"
                    : "إضافة وجبة آمنة للخطة"
                  : isEn
                    ? `Swap: ${pickerMode.item.title_en}`
                    : `تبديل: ${pickerMode.item.title_ar}`}
              </h3>
              <button
                type="button"
                aria-label={isEn ? "Close" : "إغلاق"}
                onClick={() => setPickerMode(null)}
                className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:text-ink"
              >
                <CloseIcon className="h-4.5 w-4.5" />
              </button>
            </div>

            <div className="space-y-3 border-b bg-canvas/50 p-4">
              {pickerMode.kind === "add" && (
                <div className="grid grid-cols-3 gap-2 text-xs">
                  <input
                    type="date"
                    className="min-h-9 rounded-lg border bg-white px-2"
                    value={pickerDate}
                    onChange={(e) => setPickerDate(e.target.value)}
                  />
                  <select
                    className="min-h-9 rounded-lg border bg-white px-2 font-semibold"
                    value={pickerMealType}
                    onChange={(e) => setPickerMealType(e.target.value as MealPlanMealType)}
                  >
                    {(["breakfast", "lunch", "dinner", "snack"] as MealPlanMealType[]).map((mt) => (
                      <option key={mt} value={mt}>
                        {MEAL_TYPE_LABELS[lang][mt]}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={20}
                    className="min-h-9 rounded-lg border bg-white px-2 font-semibold"
                    value={pickerServings}
                    onChange={(e) => setPickerServings(Number(e.target.value))}
                  />
                </div>
              )}

              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void searchPickerRecipes(pickerQuery);
                }}
                className="fw-search-shell flex items-center gap-1 rounded-xl p-1"
              >
                <span className="flex h-9 w-8 items-center justify-center text-brand/80">
                  <SearchIcon className="h-4 w-4" />
                </span>
                <input
                  className="fw-bare-input min-h-9 min-w-0 flex-1 px-1 text-sm"
                  placeholder={isEn ? "Search allergy-safe recipes..." : "ابحث في الوصفات الآمنة..."}
                  value={
                    (pickerVoice.listening || pickerVoice.transcribing) && pickerVoice.interimText
                      ? pickerVoice.interimText
                      : pickerQuery
                  }
                  readOnly={pickerVoice.listening || pickerVoice.transcribing}
                  onChange={(e) => setPickerQuery(e.target.value)}
                />
                <InlineVoiceMicButton
                  listening={pickerVoice.listening}
                  transcribing={pickerVoice.transcribing}
                  disabled={pickerBusy}
                  onClick={pickerVoice.toggleListening}
                />
                <button
                  type="submit"
                  disabled={pickerBusy}
                  className="min-h-9 rounded-lg bg-brand px-4 text-xs font-bold text-white"
                >
                  {isEn ? "Search" : "بحث"}
                </button>
              </form>
            </div>

            <div className="flex-1 space-y-2 overflow-y-auto p-4">
              {pickerBusy && (
                <p className="py-6 text-center text-sm text-muted">
                  {isEn ? "Loading safe recipes..." : "جاري تحميل الوصفات الآمنة..."}
                </p>
              )}
              {!pickerBusy && pickerResults.length === 0 && (
                <p className="py-6 text-center text-sm text-muted">
                  {isEn ? "No matching safe recipes." : "لا توجد وصفات آمنة مطابقة."}
                </p>
              )}
              {!pickerBusy &&
                pickerResults.map((rec) => (
                  <button
                    key={rec.recipe_id}
                    type="button"
                    onClick={() => void handlePickRecipe(rec)}
                    className="flex w-full items-center gap-3 rounded-2xl border bg-white p-2.5 text-start hover:border-brand hover:bg-brand-soft/40"
                  >
                    {rec.image_url && (
                      <img
                        src={rec.image_url}
                        alt={pickLocalized(lang, rec.title_ar, rec.title_en)}
                        className="h-14 w-14 shrink-0 rounded-xl object-cover"
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-extrabold text-ink">
                        {pickLocalized(lang, rec.title_ar, rec.title_en)}
                      </p>
                      <p className="text-[11px] text-muted">
                        {rec.cuisine ? getCuisineLabel(rec.cuisine, lang) : ""} · {rec.ingredients.length}{" "}
                        {isEn ? "ingredients" : "مكوّن"}
                      </p>
                    </div>
                  </button>
                ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
