import { useEffect, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import {
  api,
  ApiError,
  DEFAULT_STORE_FEATURE_FLAGS,
  type CartOut,
  type CustomerAddress,
  type OrderOut,
  type PaymentMethod,
  type PublicStore,
  type StoreBanner,
  type StorefrontOffer,
  type StoreOfferPromo,
} from "./lib/api";
import { COPY, getUnitLabel, pickLocalized, type Lang } from "./lib/i18n";

const CATEGORY_LABELS: Record<string, { ar: string; en: string }> = {
  "beverages-and-beverages-preparations": { ar: "مشروبات وعصائر", en: "Beverages" },
  beverages: { ar: "مشروبات", en: "Beverages" },
  "plant-based-foods-and-beverages": { ar: "منتجات نباتية", en: "Plant-Based" },
  "plant-based-foods": { ar: "منتجات نباتية", en: "Plant-Based" },
  dairies: { ar: "ألبان وأجبان", en: "Dairy" },
  dairy: { ar: "ألبان وأجبان", en: "Dairy" },
  "fermented-foods": { ar: "ألبان ومخمرّات", en: "Fermented & Dairy" },
  "fermented-milk-products": { ar: "زبادي وألبان", en: "Yogurt & Milk" },
  snacks: { ar: "سناكس وتسالي", en: "Snacks" },
  "sweet-snacks": { ar: "حلويات وسناكس", en: "Sweet Snacks" },
  "salty-snacks": { ar: "مقرمشات وموالح", en: "Salty Snacks" },
  "cereals-and-potatoes": { ar: "حبوب ونشويات", en: "Cereals & Staples" },
  "breakfast-cereals": { ar: "حبوب الإفطار", en: "Breakfast Cereals" },
  breads: { ar: "مخبوزات", en: "Bakery" },
  bakery: { ar: "مخبوزات", en: "Bakery" },
  meats: { ar: "لحوم ودواجن", en: "Meat & Poultry" },
  "seafood": { ar: "أسماك ومأكولات بحرية", en: "Seafood" },
  produce: { ar: "خضار وفواكه", en: "Produce" },
  "fruits-and-vegetables-based-foods": { ar: "خضار وفواكه", en: "Fruits & Veg" },
  "oils-and-fats": { ar: "زيوت وسمن", en: "Oils & Fats" },
  condiments: { ar: "توابل وصوصات", en: "Condiments" },
  sauces: { ar: "صوصات", en: "Sauces" },
  spices: { ar: "توابل وبهارات", en: "Spices" },
  pantry: { ar: "بقالة جافة", en: "Pantry" },
  groceries: { ar: "بقالة", en: "Groceries" },
  waters: { ar: "مياه معدنية", en: "Water" },
  water: { ar: "مياه معدنية", en: "Water" },
  juices: { ar: "عصائر", en: "Juices" },
  "sweetened-beverages": { ar: "مشروبات غازية وعصائر", en: "Soft Drinks" },
  "canned-foods": { ar: "معلبات", en: "Canned Goods" },
  "frozen-foods": { ar: "مجمدات", en: "Frozen" },
  "baby-foods": { ar: "أغذية أطفال", en: "Baby Foods" },
  "baby food": { ar: "أغذية أطفال", en: "Baby Foods" },
  desserts: { ar: "حلويات", en: "Desserts" },
  uncategorized: { ar: "أصناف متنوعة", en: "Other" },
  other: { ar: "أصناف متنوعة", en: "Other" },
};

function formatStoreCategory(slug: string, lang: Lang): string {
  const key = slug.trim().toLowerCase();
  const known = CATEGORY_LABELS[key];
  if (known) return lang === "en" ? known.en : known.ar;
  const cleaned = key.replace(/^en:/, "").replace(/[-_]+/g, " ").trim();
  if (!cleaned) return lang === "en" ? "Other" : "أخرى";
  return cleaned.replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatPct(value: string): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return value;
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
}

function formatPackSize(value: string | null | undefined, unit: string | null | undefined, lang: Lang): string | null {
  if (!value) return null;
  const n = Number(value);
  const cleanNum = Number.isFinite(n) ? (Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))) : value;
  if (!unit) return cleanNum;
  return `${cleanNum} ${getUnitLabel(unit as Parameters<typeof getUnitLabel>[0], lang)}`;
}
import {
  CheckCircleIcon,
  CloseIcon,
  InlineVoiceMicButton,
  PlusIcon,
  SearchIcon,
  ShoppingBagIcon,
  StoreIcon,
  TrashIcon,
} from "./components/Icons";
import { OrderTrackingCard } from "./components/OrderTrackingCard";
import { useArabicVoiceInput } from "./lib/voiceAndShoppingNlp";

export type StorefrontView = "catalog" | "orders";

export function StorefrontPanel({
  lang,
  token,
  householdId,
  initialQuery,
  initialView,
  onConsumeInitialQuery,
  onConsumeInitialView,
  cartDrawerOpen,
  onOpenCartDrawer,
  onCloseCartDrawer,
  onCartCountChange,
  onOpenAccount,
  onOrderPlaced,
  onInventorySynced,
}: {
  lang: Lang;
  token: string | null;
  householdId: string | null;
  initialQuery: string | null;
  initialView?: StorefrontView | null;
  onConsumeInitialQuery: () => void;
  onConsumeInitialView?: () => void;
  cartDrawerOpen: boolean;
  onOpenCartDrawer: () => void;
  onCloseCartDrawer: () => void;
  onCartCountChange: (count: number) => void;
  onOpenAccount: () => void;
  onOrderPlaced?: (orderedItemNames: string[]) => void;
  onInventorySynced?: (addedCount: number, skippedItems: string[]) => void;
}) {
  const t = COPY[lang];
  const [view, setView] = useState<StorefrontView>("catalog");
  const [stores, setStores] = useState<PublicStore[]>([]);
  const [selectedStoreId, setSelectedStoreId] = useState<string | null>(null);
  const [banners, setBanners] = useState<StoreBanner[]>([]);
  const [myOffers, setMyOffers] = useState<StoreOfferPromo[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [activeCategory, setActiveCategory] = useState("");
  const [query, setQuery] = useState(initialQuery ?? "");
  const [offers, setOffers] = useState<StorefrontOffer[]>([]);
  const [loadingOffers, setLoadingOffers] = useState(false);

  const [cart, setCart] = useState<CartOut | null>(null);
  const [cartBusyId, setCartBusyId] = useState<string | null>(null);

  const [addresses, setAddresses] = useState<CustomerAddress[]>([]);
  const [selectedAddressId, setSelectedAddressId] = useState<string | null>(null);
  const [showAddressForm, setShowAddressForm] = useState(false);
  const [addrDistrict, setAddrDistrict] = useState("");
  const [addrStreet, setAddrStreet] = useState("");
  const [addrBuilding, setAddrBuilding] = useState("");
  const [addrFloor, setAddrFloor] = useState("");
  const [addrApartment, setAddrApartment] = useState("");
  const [addrLandmark, setAddrLandmark] = useState("");
  const [addrPhone, setAddrPhone] = useState("");
  const [addrBusy, setAddrBusy] = useState(false);

  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("cod");
  const [paymentReference, setPaymentReference] = useState("");
  const [checkoutBusy, setCheckoutBusy] = useState(false);
  const [confirmedOrder, setConfirmedOrder] = useState<OrderOut | null>(null);
  const [orders, setOrders] = useState<OrderOut[]>([]);
  const [syncingOrderId, setSyncingOrderId] = useState<string | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [subBusyItemId, setSubBusyItemId] = useState<string | null>(null);
  const [orderNotice, setOrderNotice] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!initialView) return;
    setView(initialView);
    onConsumeInitialView?.();
  }, [initialView, onConsumeInitialView]);

  useEffect(() => {
    if (!cartDrawerOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCloseCartDrawer();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cartDrawerOpen, onCloseCartDrawer]);

  useEffect(() => {
    let cancelled = false;
    api
      .stores()
      .then((list) => {
        if (cancelled) return;
        setStores(list);
        if (list[0]) setSelectedStoreId(list[0].id);
      })
      .catch(() => {
        if (!cancelled) setError(lang === "ar" ? "تعذر تحميل المتجر حاليًا." : "Unable to load store right now.");
      });
    return () => {
      cancelled = true;
    };
  }, [lang]);

  useEffect(() => {
    if (!selectedStoreId) return;
    let cancelled = false;
    api
      .storeCategories(selectedStoreId)
      .then((list) => {
        if (!cancelled) setCategories(list);
      })
      .catch(() => undefined);
    api
      .publicBanners(selectedStoreId)
      .then((list) => {
        if (!cancelled) setBanners(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [selectedStoreId]);

  const loadOffers = async (storeId: string, q: string, cat: string) => {
    setLoadingOffers(true);
    setError(null);
    try {
      const list = await api.storefrontOffers(storeId, {
        query: q || undefined,
        category: cat || undefined,
        limit: 50,
      });
      setOffers(list);
    } catch {
      setError(lang === "ar" ? "تعذر تحميل المنتجات حاليًا." : "Unable to load products right now.");
    } finally {
      setLoadingOffers(false);
    }
  };

  useEffect(() => {
    if (!selectedStoreId) return;
    const seed = initialQuery ?? "";
    if (initialQuery !== null) {
      setQuery(initialQuery);
      setView("catalog");
      onConsumeInitialQuery();
    }
    void loadOffers(selectedStoreId, seed, activeCategory);
  }, [selectedStoreId, initialQuery]);

  useEffect(() => {
    if (!token || !householdId || !selectedStoreId) {
      setCart(null);
      setOrders([]);
      setMyOffers([]);
      onCartCountChange(0);
      return;
    }
    let cancelled = false;
    Promise.all([
      api.cart(householdId, selectedStoreId, token).catch(() => null),
      api.addresses(householdId, token).catch(() => [] as CustomerAddress[]),
      api.orders(householdId, token).catch(() => [] as OrderOut[]),
      api.myStoreOffers(selectedStoreId, token).catch(() => [] as StoreOfferPromo[]),
    ]).then(([cartRes, addrRes, orderRes, myOffersRes]) => {
      if (cancelled) return;
      if (cartRes) {
        setCart(cartRes);
        onCartCountChange(cartRes.items.reduce((sum, item) => sum + item.qty, 0));
      }
      setAddresses(addrRes);
      if (addrRes.length > 0) {
        setSelectedAddressId((prev) => (prev && addrRes.some((a) => a.id === prev) ? prev : addrRes[0].id));
      } else {
        setShowAddressForm(true);
      }
      setOrders(orderRes);
      setMyOffers(myOffersRes);
    });
    return () => {
      cancelled = true;
    };
  }, [token, householdId, selectedStoreId]);

  const selectedStore = stores.find((s) => s.id === selectedStoreId) ?? null;
  const storeFlags = { ...DEFAULT_STORE_FEATURE_FLAGS, ...(selectedStore?.feature_flags || {}) };
  const storeIsOpen = selectedStore?.store_is_open ?? true;
  const minOrderEgp = Number(selectedStore?.min_order_egp ?? 0);
  const freeDeliveryAt = selectedStore?.free_delivery_threshold_egp
    ? Number(selectedStore.free_delivery_threshold_egp)
    : null;
  const cartSubtotalNum = Number(cart?.subtotal_egp ?? 0);
  const belowMinOrder = minOrderEgp > 0 && cartSubtotalNum < minOrderEgp;
  const cartQtyByOffer = new Map((cart?.items ?? []).map((item) => [item.store_offer_id, item.qty]));
  const totalCartItems = cart?.items.reduce((sum, item) => sum + item.qty, 0) ?? 0;

  const updateQty = async (storeOfferId: string, nextQty: number) => {
    if (!token || !householdId || !selectedStoreId) {
      setError(token ? t.createHouseholdToCheckout : t.signInToCheckout);
      onOpenCartDrawer();
      return;
    }
    setCartBusyId(storeOfferId);
    setError(null);
    setConfirmedOrder(null);
    try {
      const updated =
        nextQty <= 0
          ? await api.removeCartItem(householdId, selectedStoreId, storeOfferId, token)
          : await api.upsertCartItem(householdId, selectedStoreId, { store_offer_id: storeOfferId, qty: nextQty }, token);
      setCart(updated);
      onCartCountChange(updated.items.reduce((sum, item) => sum + item.qty, 0));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : lang === "ar" ? "تعذر تحديث السلة." : "Could not update cart.");
    } finally {
      setCartBusyId(null);
    }
  };

  const handleSaveAddress = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !householdId) return;
    setAddrBusy(true);
    setError(null);
    try {
      const created = await api.createAddress(
        householdId,
        {
          label: "home",
          district: addrDistrict.trim(),
          street: addrStreet.trim(),
          building: addrBuilding.trim(),
          floor: addrFloor.trim() || null,
          apartment: addrApartment.trim() || null,
          landmark: addrLandmark.trim() || null,
          phone: addrPhone.trim(),
          is_default: addresses.length === 0,
        },
        token,
      );
      setAddresses((prev) => [created, ...prev]);
      setSelectedAddressId(created.id);
      setShowAddressForm(false);
      setAddrDistrict("");
      setAddrStreet("");
      setAddrBuilding("");
      setAddrFloor("");
      setAddrApartment("");
      setAddrLandmark("");
      setAddrPhone("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : lang === "ar" ? "تعذر حفظ العنوان." : "Could not save address.");
    } finally {
      setAddrBusy(false);
    }
  };

  const handleDeleteAddress = async (addressId: string) => {
    if (!token || !householdId) return;
    try {
      await api.deleteAddress(householdId, addressId, token);
      const next = addresses.filter((a) => a.id !== addressId);
      setAddresses(next);
      setSelectedAddressId(next[0]?.id ?? null);
    } catch {
      setError(lang === "ar" ? "تعذر حذف العنوان." : "Could not delete address.");
    }
  };

  const handleCheckout = async () => {
    if (!token || !householdId || !selectedStoreId || !selectedAddressId) return;
    const orderedNames = (cart?.items ?? []).flatMap((item) => [item.name_ar, item.name_en].filter(Boolean) as string[]);
    setCheckoutBusy(true);
    setError(null);
    try {
      const order = await api.checkoutCart(
        householdId,
        selectedStoreId,
        {
          address_id: selectedAddressId,
          payment_method: paymentMethod,
          payment_reference: paymentMethod !== "cod" ? paymentReference.trim() || null : null,
        },
        token,
      );
      setConfirmedOrder(order);
      setPaymentReference("");
      const [freshCart, freshOrders] = await Promise.all([
        api.cart(householdId, selectedStoreId, token).catch(() => null),
        api.orders(householdId, token).catch(() => [] as OrderOut[]),
      ]);
      setCart(freshCart);
      onCartCountChange(0);
      setOrders(freshOrders);
      onOrderPlaced?.(orderedNames);
      onCloseCartDrawer();
      setView("orders");
      void loadOffers(selectedStoreId, query.trim(), activeCategory);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : lang === "ar"
            ? "تعذر إتمام الطلب الآن. حاول مرة أخرى."
            : "Could not complete checkout. Please try again.",
      );
    } finally {
      setCheckoutBusy(false);
    }
  };

  const handleSyncOrder = async (order: OrderOut) => {
    if (!token || !householdId) return;
    setSyncingOrderId(order.id);
    setOrderNotice(null);
    setError(null);
    try {
      const res = await api.syncOrderToInventory(householdId, order.id, token);
      if (res.already_synced || res.added_batches.length > 0) {
        setOrders((prev) => prev.map((o) => (o.id === order.id ? { ...o, inventory_synced: true } : o)));
      }
      if (res.already_synced) {
        setOrderNotice({
          tone: "ok",
          text: lang === "ar" ? "هذا الطلب مضاف إلى مخزونك بالفعل." : "This order is already synced to your Pantry.",
        });
      } else if (res.added_batches.length > 0) {
        setOrderNotice({
          tone: "ok",
          text:
            lang === "ar"
              ? `تمت إضافة ${res.added_batches.length} أصناف من الطلب لمخزونك بنجاح.`
              : `Added ${res.added_batches.length} items from this order to your Pantry.`,
        });
        onInventorySynced?.(res.added_batches.length, res.skipped_items);
      } else {
        setOrderNotice({
          tone: "warn",
          text:
            lang === "ar"
              ? "تعذر مطابقة وحدات أصناف هذا الطلب تلقائيًا؛ أضفها يدويًا من صفحة مخزوني."
              : "Could not auto-match units for this order; add them manually in Pantry.",
        });
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : lang === "ar"
            ? "تعذر إضافة الطلب للمخزون حاليًا."
            : "Unable to sync order to Pantry right now.",
      );
    } finally {
      setSyncingOrderId(null);
    }
  };

  const handleCancelOrder = async (order: OrderOut) => {
    if (!token || !householdId) return;
    setCancellingOrderId(order.id);
    setOrderNotice(null);
    setError(null);
    try {
      await api.cancelCustomerOrder(householdId, order.id, "customer_request", token);
      const freshOrders = await api.orders(householdId, token);
      setOrders(freshOrders);
      setOrderNotice({
        tone: "warn",
        text: lang === "ar" ? "تم إلغاء الطلب وتحرير الكمية بنجاح." : "Order cancelled and stock released.",
      });
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : lang === "ar"
            ? "تعذر إلغاء الطلب حاليًا."
            : "Could not cancel this order.",
      );
    } finally {
      setCancellingOrderId(null);
    }
  };

  const handleDecideSubstitution = async (
    orderId: string,
    itemId: string,
    decision: "approve" | "reject",
  ) => {
    if (!token || !householdId) return;
    setSubBusyItemId(itemId);
    setOrderNotice(null);
    setError(null);
    try {
      await api.decideSubstitution(householdId, orderId, itemId, decision, token);
      const freshOrders = await api.orders(householdId, token);
      setOrders(freshOrders);
      setOrderNotice({
        tone: decision === "approve" ? "ok" : "warn",
        text:
          decision === "approve"
            ? lang === "ar"
              ? "تم اعتماد البديل الآمن وتحديث طلبك."
              : "Safe substitute approved and added to your order."
            : lang === "ar"
              ? "تم رفض البديل وسيستكمل المحضّر باقي الطلب."
              : "Substitute rejected. The picker will continue with the rest of your order.",
      });
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : lang === "ar"
            ? "تعذر تسجيل قرارك حاليًا."
            : "Could not save your substitution decision.",
      );
    } finally {
      setSubBusyItemId(null);
    }
  };

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    if (!selectedStoreId) return;
    setView("catalog");
    void loadOffers(selectedStoreId, query.trim(), activeCategory);
  };

  const storeVoice = useArabicVoiceInput((transcript) => {
    setQuery(transcript);
    if (!selectedStoreId) return;
    setView("catalog");
    void loadOffers(selectedStoreId, transcript.trim(), activeCategory);
  }, token);

  return (
    <div className="fw-enter mx-auto w-full max-w-6xl space-y-6">
      {/* Store Closed Banner */}
      {selectedStore && !storeIsOpen && (
        <div className="rounded-2xl border border-danger/30 bg-danger-soft px-4 py-3 text-center text-sm font-extrabold text-danger">
          {lang === "ar"
            ? "المتجر مغلق مؤقتًا لاستقبال الطلبات — يمكنك تصفح المنتجات وحفظها في سلتك."
            : "Store is temporarily closed for new orders — you can still browse."}
        </div>
      )}

      {/* Promo Banners Carousel */}
      {storeFlags.enable_promo_banners && banners.length > 0 && view === "catalog" && (
        <section className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-1">
          {banners.map((b) => {
            const themeGrad =
              b.gradient_theme === "emerald"
                ? "from-[#047857] via-[#059669] to-[#0f172a]"
                : b.gradient_theme === "navy"
                  ? "from-[#0f172a] via-[#1e3a8a] to-[#334155]"
                  : b.gradient_theme === "sunset"
                    ? "from-[#be123c] via-[#f97316] to-[#facc15]"
                    : "from-[#F96302] via-[#ea580c] to-[#182230]";
            return (
              <article
                key={b.id}
                className={`relative min-w-[88%] snap-start overflow-hidden rounded-3xl bg-gradient-to-l ${themeGrad} p-5 text-white shadow-sm sm:min-w-[460px] sm:flex-1`}
              >
                {b.image_url && (
                  <img
                    src={b.image_url}
                    alt={pickLocalized(lang, b.title_ar, b.title_en)}
                    className="pointer-events-none absolute inset-0 h-full w-full object-cover opacity-30"
                  />
                )}
                <div className="relative space-y-1.5">
                  {b.badge_text_ar && (
                    <span className="inline-block rounded-full bg-white/25 px-3 py-0.5 text-[11px] font-extrabold">
                      {pickLocalized(lang, b.badge_text_ar, b.badge_text_en)}
                    </span>
                  )}
                  <h3 className="text-lg font-extrabold sm:text-xl">
                    {pickLocalized(lang, b.title_ar, b.title_en)}
                  </h3>
                  {(b.subtitle_ar || b.subtitle_en) && (
                    <p className="text-xs font-medium text-white/90 sm:text-sm">
                      {pickLocalized(lang, b.subtitle_ar ?? "", b.subtitle_en)}
                    </p>
                  )}
                </div>
              </article>
            );
          })}
        </section>
      )}

      {/* Personal & Segment Offers Strip */}
      {token && myOffers.length > 0 && view === "catalog" && (
        <section className="space-y-2 rounded-3xl border border-safe/30 bg-safe-soft/35 p-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-extrabold text-safe">
              {lang === "ar" ? "عروضك الخاصة" : "Your Special Offers"}
            </h3>
            <span className="rounded-full bg-safe px-2.5 py-0.5 text-[10px] font-extrabold text-white">
              {myOffers.length}
            </span>
          </div>
          <div className="flex gap-2.5 overflow-x-auto pb-1">
            {myOffers.map((off) => (
              <div
                key={off.id}
                className="min-w-[220px] shrink-0 rounded-2xl border border-safe/25 bg-white p-3 text-xs shadow-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <strong className="text-ink">
                    {pickLocalized(lang, off.title_ar ?? "", off.title_en) ||
                      (lang === "ar" ? "عرض خاص" : "Special Offer")}
                  </strong>
                  <span dir="ltr" className="rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-extrabold text-brand">
                    {off.discount_type === "percent"
                      ? `-${formatPct(off.discount_value)}%`
                      : `-${off.discount_value} ${t.egp}`}
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-muted">
                  {off.product_name_ar
                    ? `${lang === "ar" ? "على منتج:" : "On:"} ${off.product_name_ar}`
                    : lang === "ar"
                      ? "على كامل السلة"
                      : "Cart-wide"}
                  {Number(off.min_order_egp) > 0
                    ? ` · ${lang === "ar" ? "حد أدنى" : "Min"} ${off.min_order_egp} ${t.egp}`
                    : ""}
                </p>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Header, Top Segmented Switcher (Products | My Orders) & Search */}
      <section className="fw-card space-y-4 p-5 sm:p-7">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
              <StoreIcon className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-2xl font-extrabold text-ink">
                {selectedStore ? pickLocalized(lang, selectedStore.name_ar, selectedStore.name_en) : t.storeTitle}
              </h2>
              <p className="text-sm text-muted">{t.storeSubtitle}</p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {selectedStore && (
              <span className="rounded-full bg-surface-subtle px-3.5 py-1.5 text-xs font-bold text-ink">
                {t.deliveryFee}: {selectedStore.delivery_fee_egp} {t.egp}
              </span>
            )}
            <button
              type="button"
              onClick={onOpenCartDrawer}
              className="inline-flex min-h-10 items-center gap-2 rounded-xl bg-brand px-4 text-xs font-extrabold text-white shadow-xs hover:bg-brand-hover"
            >
              <ShoppingBagIcon className="h-4 w-4" />
              <span>{t.viewCart}</span>
              {totalCartItems > 0 && (
                <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-extrabold text-brand">
                  {totalCartItems}
                </span>
              )}
            </button>
          </div>
        </div>

        {/* Realistic Top Segmented Switcher */}
        <div className="flex items-center gap-2 rounded-2xl bg-surface-subtle p-1.5" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={view === "catalog"}
            onClick={() => {
              setError(null);
              setView("catalog");
            }}
            className={`flex min-h-10 flex-1 items-center justify-center gap-2 rounded-xl px-4 text-xs font-extrabold transition-colors sm:text-sm ${
              view === "catalog" ? "bg-white text-brand shadow-xs" : "text-muted hover:text-ink"
            }`}
          >
            <StoreIcon className="h-4 w-4" />
            <span>
              {t.productsTab} ({offers.length})
            </span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === "orders"}
            onClick={() => {
              setError(null);
              setView("orders");
            }}
            className={`flex min-h-10 flex-1 items-center justify-center gap-2 rounded-xl px-4 text-xs font-extrabold transition-colors sm:text-sm ${
              view === "orders" ? "bg-white text-brand shadow-xs" : "text-muted hover:text-ink"
            }`}
          >
            <ShoppingBagIcon className="h-4 w-4" />
            <span>
              {t.myOrders} ({orders.length})
            </span>
          </button>
        </div>

        {view === "catalog" && (
          <>
            <form onSubmit={handleSearch} className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5">
              <span className="flex h-10 w-9 shrink-0 items-center justify-center text-brand/80" aria-hidden="true">
                <SearchIcon className="h-4.5 w-4.5" />
              </span>
              <input
                className="fw-bare-input min-h-10 min-w-0 flex-1 px-1 text-sm text-ink placeholder:text-muted/80 sm:text-base"
                placeholder={t.storeSearchPlaceholder}
                value={
                  (storeVoice.listening || storeVoice.transcribing) && storeVoice.interimText
                    ? storeVoice.interimText
                    : query
                }
                readOnly={storeVoice.listening || storeVoice.transcribing}
                onChange={(e) => setQuery(e.target.value)}
              />
              <InlineVoiceMicButton
                listening={storeVoice.listening}
                transcribing={storeVoice.transcribing}
                disabled={loadingOffers}
                onClick={storeVoice.toggleListening}
              />
              <button
                type="submit"
                disabled={loadingOffers || storeVoice.listening || storeVoice.transcribing}
                className="min-h-10 shrink-0 rounded-xl bg-brand px-5 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
              >
                {loadingOffers ? t.searching : t.search}
              </button>
            </form>
            {storeVoice.voiceError && (
              <div className="rounded-2xl border border-danger/25 bg-danger-soft px-4 py-2.5 text-xs font-semibold text-danger">
                {storeVoice.voiceError}
              </div>
            )}

            {categories.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 pb-1">
                <button
                  type="button"
                  onClick={() => {
                    setActiveCategory("");
                    if (selectedStoreId) void loadOffers(selectedStoreId, query.trim(), "");
                  }}
                  className={`rounded-full border px-4 py-1.5 text-xs font-bold ${
                    activeCategory === "" ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                  }`}
                >
                  {t.all}
                </button>
                {categories.map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    onClick={() => {
                      setActiveCategory(cat);
                      if (selectedStoreId) void loadOffers(selectedStoreId, query.trim(), cat);
                    }}
                    className={`rounded-full border px-4 py-1.5 text-xs font-bold ${
                      activeCategory === cat ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                    }`}
                  >
                    {formatStoreCategory(cat, lang)}
                  </button>
                ))}
              </div>
            )}
          </>
        )}
      </section>

      {error && (
        <div className="rounded-2xl border border-danger/25 bg-danger-soft px-4 py-3 text-sm font-semibold text-danger">
          {error}
        </div>
      )}

      {orderNotice && (
        <div
          className={`rounded-2xl border px-4 py-3 text-sm font-semibold ${
            orderNotice.tone === "ok"
              ? "border-safe/25 bg-safe-soft text-safe"
              : "border-brand/25 bg-brand-soft text-brand"
          }`}
        >
          {orderNotice.text}
        </div>
      )}

      {confirmedOrder && view === "orders" && (
        <div className="fw-celebrate rounded-3xl border border-safe/35 bg-safe-soft p-5 sm:p-6">
          <div className="flex flex-wrap items-center gap-3">
            <CheckCircleIcon className="h-6 w-6 text-safe" />
            <div>
              <h3 className="text-base font-extrabold text-safe">{t.orderConfirmed}</h3>
              <p className="text-xs font-semibold text-ink">
                {t.orderNumber} <span className="font-mono">{confirmedOrder.order_number}</span> · {t.total}:{" "}
                <strong>
                  {confirmedOrder.payable_total_egp} {t.egp}
                </strong>
              </p>
            </div>
          </div>
        </div>
      )}

      {/* VIEW 1: FULL-WIDTH CATALOG GRID */}
      {view === "catalog" && (
        <div className="space-y-4">
          {loadingOffers && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
              {Array.from({ length: 8 }, (_, i) => (
                <div key={i} className="fw-card overflow-hidden">
                  <div className="fw-skeleton h-40 w-full" />
                  <div className="space-y-2 p-4">
                    <div className="fw-skeleton h-4 w-3/4 rounded" />
                    <div className="fw-skeleton h-4 w-1/2 rounded" />
                  </div>
                </div>
              ))}
            </div>
          )}

          {!loadingOffers && offers.length === 0 && (
            <div className="fw-card p-10 text-center text-sm text-muted">
              {lang === "ar" ? "لا توجد منتجات مطابقة حاليًا." : "No matching products right now."}
            </div>
          )}

          {!loadingOffers && offers.length > 0 && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4 lg:grid-cols-4">
              {offers.map((offer) => {
                const qtyInCart = cartQtyByOffer.get(offer.store_offer_id) ?? 0;
                const hasMarkdown = Number(offer.markdown_pct) > 0;
                const name = pickLocalized(lang, offer.product.name_ar, offer.product.name_en);
                const busy = cartBusyId === offer.store_offer_id;
                return (
                  <article key={offer.store_offer_id} className="fw-card-interactive flex flex-col overflow-hidden">
                    <div className="relative flex h-40 items-center justify-center bg-white p-3 sm:h-44">
                      {offer.product.image_url ? (
                        <img
                          src={offer.product.image_url}
                          alt={name}
                          className="h-full w-full object-contain"
                          loading="lazy"
                        />
                      ) : (
                        <StoreIcon className="h-10 w-10 text-muted/40" />
                      )}
                      {hasMarkdown && (
                        <span dir="ltr" className="absolute top-2.5 right-2.5 rounded-full bg-danger px-2.5 py-0.5 text-[11px] font-bold text-white">
                          -{formatPct(offer.markdown_pct)}%
                        </span>
                      )}
                    </div>
                    <div className="flex flex-1 flex-col justify-between gap-3 border-t bg-canvas/35 p-3.5 sm:p-4">
                      <div className="space-y-1">
                        <h3 className="line-clamp-2 text-xs font-extrabold text-ink sm:text-sm">{name}</h3>
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium text-muted">
                          {offer.product.brand && <span className="truncate">{offer.product.brand}</span>}
                          {formatPackSize(offer.product.pack_size_value, offer.product.pack_size_unit, lang) && (
                            <span className="rounded-md bg-white px-1.5 py-0.5 text-[10px] font-bold text-ink border border-ink/10">
                              {formatPackSize(offer.product.pack_size_value, offer.product.pack_size_unit, lang)}
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="space-y-2.5">
                        <div className="flex flex-wrap items-baseline justify-between gap-1.5">
                          <div className="flex items-baseline gap-1.5">
                            <span className="text-sm font-extrabold text-brand sm:text-base">
                              {offer.sell_price_egp} {t.egp}
                            </span>
                            {hasMarkdown && (
                              <span className="text-[11px] text-muted line-through">{offer.price_egp}</span>
                            )}
                          </div>
                          <span className="text-[10px] font-semibold text-safe sm:text-[11px]">
                            {offer.sellable_qty} {t.inStock}
                          </span>
                        </div>

                        {qtyInCart > 0 ? (
                          <div className="flex items-center justify-between rounded-xl border border-brand/30 bg-white p-1">
                            <button
                              type="button"
                              disabled={busy}
                              aria-label={lang === "ar" ? "إنقاص الكمية" : "Decrease quantity"}
                              onClick={() => void updateQty(offer.store_offer_id, qtyInCart - 1)}
                              className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-soft font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
                            >
                              −
                            </button>
                            <span className="text-sm font-extrabold text-ink">{qtyInCart}</span>
                            <button
                              type="button"
                              disabled={busy || qtyInCart >= offer.sellable_qty}
                              aria-label={lang === "ar" ? "زيادة الكمية" : "Increase quantity"}
                              onClick={() => void updateQty(offer.store_offer_id, qtyInCart + 1)}
                              className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand font-bold text-white hover:bg-brand-hover disabled:opacity-40"
                            >
                              +
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            disabled={busy || offer.sellable_qty <= 0}
                            onClick={() => void updateQty(offer.store_offer_id, 1)}
                            className="flex min-h-10 w-full items-center justify-center gap-1.5 rounded-xl bg-brand px-3 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-40"
                          >
                            <PlusIcon className="h-3.5 w-3.5" />
                            <span>{t.addToCart}</span>
                          </button>
                        )}
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* VIEW 2: TOP ORDERS TAB */}
      {view === "orders" && (
        <section className="fw-card space-y-4 p-5 sm:p-7">
          <div className="flex items-center justify-between">
            <h3 className="text-lg font-extrabold text-ink">
              {t.myOrders} ({orders.length})
            </h3>
            <button
              type="button"
              onClick={() => {
              setError(null);
              setView("catalog");
            }}
              className="text-xs font-bold text-brand hover:underline"
            >
              {lang === "ar" ? "تصفح المنتجات" : "Browse products"}
            </button>
          </div>

          {!token || !householdId ? (
            <div className="space-y-3 rounded-2xl bg-canvas p-6 text-center text-sm text-muted">
              <p>{!token ? t.signInToCheckout : t.createHouseholdToCheckout}</p>
              <button
                type="button"
                onClick={onOpenAccount}
                className="min-h-10 rounded-xl bg-brand px-6 text-xs font-bold text-white hover:bg-brand-hover"
              >
                {!token ? t.loginBtn : t.setupHouseholdCta}
              </button>
            </div>
          ) : orders.length === 0 ? (
            <div className="space-y-3 rounded-2xl bg-canvas p-8 text-center">
              <ShoppingBagIcon className="mx-auto h-8 w-8 text-muted/50" />
              <p className="text-sm font-semibold text-ink">{t.noOrders}</p>
              <button
                type="button"
                onClick={() => {
              setError(null);
              setView("catalog");
            }}
                className="min-h-10 rounded-xl bg-brand px-5 text-xs font-bold text-white hover:bg-brand-hover"
              >
                {lang === "ar" ? "ابدأ التسوق" : "Start shopping"}
              </button>
            </div>
          ) : (
            <div className="space-y-3">
              {orders.map((order) => (
                <article key={order.id} className="space-y-3 rounded-2xl border bg-canvas/55 p-4 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-extrabold text-ink">{order.order_number}</span>
                      <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-[11px] font-bold text-brand">
                        {t.orderStatus[order.status]}
                      </span>
                      <span className="rounded-full border bg-white px-2.5 py-0.5 text-[11px] font-semibold text-muted">
                        {order.payment_method.toUpperCase()}
                      </span>
                    </div>
                    <strong className="text-brand">
                      {order.payable_total_egp} {t.egp}
                    </strong>
                  </div>

                  {order.status !== "cancelled" && (() => {
                    const steps: Array<{ key: OrderOut["status"]; ar: string; en: string }> = [
                      { key: "pending", ar: "بانتظار التأكيد", en: "Pending" },
                      { key: "confirmed", ar: "استُلم بالمخزن", en: "Received" },
                      { key: "picking", ar: "تحضير وتغليف", en: "Preparing" },
                      { key: "packed", ar: "جاهز للتوصيل", en: "Packed" },
                      { key: "out_for_delivery", ar: "في الطريق", en: "On the way" },
                      { key: "delivered", ar: "تم التسليم", en: "Delivered" },
                    ];
                    const currentIdx = steps.findIndex((s) => s.key === order.status);
                    return (
                      <div className="space-y-1.5 rounded-xl bg-white/80 p-3">
                        <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6">
                          {steps.map((st, idx) => {
                            const done = idx <= currentIdx;
                            return (
                              <div key={st.key} className="flex flex-col items-center gap-1 text-center">
                                <span
                                  className={`h-1.5 w-full rounded-full ${
                                    done ? "bg-safe" : "bg-line"
                                  }`}
                                />
                                <span
                                  className={`text-[10px] font-bold leading-tight ${
                                    idx === currentIdx
                                      ? "text-brand"
                                      : done
                                        ? "text-safe"
                                        : "text-muted/70"
                                  }`}
                                >
                                  {lang === "ar" ? st.ar : st.en}
                                </span>
                              </div>
                            );
                          })}
                        </div>
                        {order.status === "out_for_delivery" && (order.driver_name || order.driver_phone) && (
                          <p className="text-[11px] font-bold text-ink">
                            🛵 {lang === "ar" ? "المندوب:" : "Driver:"} {order.driver_name || "—"}{" "}
                            {order.driver_phone ? `· ${order.driver_phone}` : ""}
                          </p>
                        )}
                      </div>
                    );
                  })()}

                  {order.items.length > 0 && (
                    <p className="text-xs leading-relaxed text-muted">
                      {order.items
                        .map((item) => `${pickLocalized(lang, item.name_ar, item.name_en)} × ${item.qty}`)
                        .join(" · ")}
                    </p>
                  )}

                  {token &&
                    householdId &&
                    (order.status === "out_for_delivery" || order.status === "delivery_failed") && (
                      <OrderTrackingCard
                        lang={lang}
                        token={token}
                        householdId={householdId}
                        order={order}
                      />
                    )}

                  {order.items
                    .filter((item) => item.substitution_status === "proposed")
                    .map((item) => {
                      const diffNum = Number(item.substitution_price_diff_egp ?? "0");
                      const origName = pickLocalized(lang, item.name_ar, item.name_en);
                      const subName =
                        pickLocalized(
                          lang,
                          item.proposed_substitute_name_ar,
                          item.proposed_substitute_name_en,
                        ) || (lang === "ar" ? "بديل آمن مقترح" : "Proposed safe substitute");
                      return (
                        <div
                          key={`sub-${item.id}`}
                          className="space-y-2.5 rounded-2xl border border-brand/35 bg-brand-soft/65 p-3.5 text-xs"
                        >
                          <div className="space-y-0.5">
                            <p className="font-extrabold text-brand">
                              {lang === "ar"
                                ? "طلب موافقة على بديل آمن"
                                : "Approval needed for safe substitute"}
                            </p>
                            <p className="text-ink">
                              <strong>{origName}</strong> ← <strong>{subName}</strong>{" "}
                              {item.proposed_substitute_price_egp && (
                                <span className="font-bold">
                                  ({item.proposed_substitute_price_egp} {t.egp} ·{" "}
                                  <span className={diffNum > 0 ? "text-danger" : "text-safe"}>
                                    {diffNum >= 0
                                      ? `+${item.substitution_price_diff_egp}`
                                      : item.substitution_price_diff_egp}{" "}
                                    {t.egp}
                                  </span>
                                  )
                                </span>
                              )}
                            </p>
                            {item.substitution_reason && (
                              <p className="text-muted">{item.substitution_reason}</p>
                            )}
                          </div>
                          <div className="flex flex-wrap gap-2">
                            <button
                              type="button"
                              disabled={subBusyItemId === item.id}
                              onClick={() => void handleDecideSubstitution(order.id, item.id, "approve")}
                              className="min-h-9 rounded-xl bg-safe px-4 text-xs font-bold text-white hover:opacity-95 disabled:opacity-50"
                            >
                              {lang === "ar" ? "موافق على البديل" : "Approve substitute"}
                            </button>
                            <button
                              type="button"
                              disabled={subBusyItemId === item.id}
                              onClick={() => void handleDecideSubstitution(order.id, item.id, "reject")}
                              className="min-h-9 rounded-xl border border-danger/35 bg-white px-4 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-50"
                            >
                              {lang === "ar" ? "رفض البديل" : "Reject substitute"}
                            </button>
                          </div>
                        </div>
                      );
                    })}

                  {order.status !== "cancelled" && (
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2.5">
                      {order.inventory_synced ? (
                        <span className="inline-flex items-center gap-1.5 rounded-full bg-safe-soft px-3 py-1 text-xs font-bold text-safe">
                          <CheckCircleIcon className="h-3.5 w-3.5" />
                          <span>{t.orderSyncedToPantry}</span>
                        </span>
                      ) : (
                        <button
                          type="button"
                          disabled={syncingOrderId === order.id}
                          onClick={() => void handleSyncOrder(order)}
                          className="inline-flex min-h-9 items-center gap-1.5 rounded-xl bg-safe px-4 text-xs font-bold text-white shadow-xs hover:opacity-95 disabled:opacity-50"
                        >
                          <CheckCircleIcon className="h-3.5 w-3.5" />
                          <span>
                            {syncingOrderId === order.id ? t.syncingOrderToPantry : t.syncOrderToPantry}
                          </span>
                        </button>
                      )}
                      {(order.status === "pending" || order.status === "confirmed") && (
                        <button
                          type="button"
                          disabled={cancellingOrderId === order.id}
                          onClick={() => void handleCancelOrder(order)}
                          className="inline-flex min-h-9 items-center gap-1.5 rounded-xl border border-danger/35 bg-white px-3.5 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-50"
                        >
                          <span>
                            {cancellingOrderId === order.id
                              ? "…"
                              : lang === "ar"
                                ? "إلغاء الطلب"
                                : "Cancel Order"}
                          </span>
                        </button>
                      )}
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Floating Sticky Cart Summary Bar (catalog only, when cart has items) */}
      {view === "catalog" &&
        totalCartItems > 0 &&
        !cartDrawerOpen &&
        createPortal(
          <div className="fixed inset-x-4 bottom-[4.75rem] z-30 mx-auto max-w-xl md:bottom-6">
            <button
              type="button"
              onClick={onOpenCartDrawer}
              className="flex min-h-14 w-full items-center justify-between gap-3 rounded-2xl bg-brand px-5 text-white shadow-xl transition-transform hover:bg-brand-hover active:scale-[0.99]"
            >
              <span className="flex items-center gap-2.5 text-sm font-extrabold">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-white text-xs font-extrabold text-brand">
                  {totalCartItems}
                </span>
                <span>{t.viewCart}</span>
              </span>
              <span className="text-sm font-extrabold">
                {cart?.estimated_total_egp ?? "0.00"} {t.egp}
              </span>
            </button>
          </div>,
          document.body,
        )}

      {/* Slide-over Cart & Checkout Drawer */}
      {cartDrawerOpen &&
        createPortal(
          <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={t.cartTitle}>
            <div
              className="fixed inset-0 bg-ink/45 backdrop-blur-[2px]"
              onClick={onCloseCartDrawer}
              aria-hidden="true"
            />
            <aside className="relative z-10 flex h-[100dvh] w-full max-w-md flex-col bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b px-5 py-4">
              <div className="flex items-center gap-2.5">
                <ShoppingBagIcon className="h-5 w-5 text-brand" />
                <h3 className="text-lg font-extrabold text-ink">{t.cartTitle}</h3>
                {totalCartItems > 0 && (
                  <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-bold text-brand">
                    {totalCartItems}
                  </span>
                )}
              </div>
              <button
                type="button"
                aria-label={t.closeCart}
                onClick={onCloseCartDrawer}
                className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:bg-surface-subtle hover:text-ink"
              >
                <CloseIcon className="h-4.5 w-4.5" />
              </button>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto p-5">
              {!token || !householdId ? (
                <div className="space-y-3 rounded-2xl bg-canvas p-5 text-center text-sm text-muted">
                  <p>{!token ? t.signInToCheckout : t.createHouseholdToCheckout}</p>
                  <button
                    type="button"
                    onClick={() => {
                      onCloseCartDrawer();
                      onOpenAccount();
                    }}
                    className="min-h-11 w-full rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand-hover"
                  >
                    {!token ? t.loginBtn : t.setupHouseholdCta}
                  </button>
                </div>
              ) : !cart || cart.items.length === 0 ? (
                <div className="space-y-3 rounded-2xl bg-canvas p-8 text-center">
                  <ShoppingBagIcon className="mx-auto h-9 w-9 text-muted/40" />
                  <p className="text-sm text-muted">{t.cartEmpty}</p>
                </div>
              ) : (
                <>
                  <ul className="divide-y">
                    {cart.items.map((item) => (
                      <li key={item.id} className="flex items-center justify-between gap-3 py-3 text-xs">
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <p className="truncate text-sm font-bold text-ink">
                            {pickLocalized(lang, item.name_ar, item.name_en)}
                          </p>
                          <p className="text-muted">
                            {item.sell_price_egp} {t.egp} × {item.qty} ={" "}
                            <strong className="text-ink">{item.line_total_egp} {t.egp}</strong>
                          </p>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <div className="flex items-center gap-1 rounded-xl border bg-canvas p-0.5">
                            <button
                              type="button"
                              disabled={cartBusyId === item.store_offer_id}
                              onClick={() => void updateQty(item.store_offer_id, item.qty - 1)}
                              className="flex h-7 w-7 items-center justify-center rounded-lg font-bold text-brand hover:bg-white disabled:opacity-40"
                            >
                              −
                            </button>
                            <span className="w-5 text-center font-extrabold text-ink">{item.qty}</span>
                            <button
                              type="button"
                              disabled={cartBusyId === item.store_offer_id || item.qty >= item.sellable_qty}
                              onClick={() => void updateQty(item.store_offer_id, item.qty + 1)}
                              className="flex h-7 w-7 items-center justify-center rounded-lg font-bold text-brand hover:bg-white disabled:opacity-40"
                            >
                              +
                            </button>
                          </div>
                          <button
                            type="button"
                            aria-label="remove"
                            onClick={() => void updateQty(item.store_offer_id, 0)}
                            className="flex h-8 w-8 items-center justify-center rounded-lg border text-muted hover:text-danger"
                          >
                            <TrashIcon className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>

                  <div className="space-y-1.5 rounded-2xl bg-canvas p-4 text-xs">
                    <div className="flex justify-between text-muted">
                      <span>{t.subtotal}</span>
                      <span className="font-bold text-ink">
                        {cart.subtotal_egp} {t.egp}
                      </span>
                    </div>
                    {Number(cart.offer_discount_egp ?? 0) > 0 && (
                      <div className="flex justify-between font-bold text-safe">
                        <span>
                          {lang === "ar" ? "خصم العرض الخاص" : "Special Offer Discount"}
                          {cart.applied_offer_title ? ` (${cart.applied_offer_title})` : ""}
                        </span>
                        <span dir="ltr" className="whitespace-nowrap">
                          -{cart.offer_discount_egp} {t.egp}
                        </span>
                      </div>
                    )}
                    <div className="flex justify-between text-muted">
                      <span>{t.deliveryFee}</span>
                      <span className="font-bold text-ink">
                        {cart.delivery_fee_egp} {t.egp}
                      </span>
                    </div>
                    <div className="flex justify-between border-t pt-2 text-sm font-extrabold text-ink">
                      <span>{t.total}</span>
                      <span className="text-brand">
                        {cart.estimated_total_egp} {t.egp}
                      </span>
                    </div>
                  </div>

                  {/* Delivery Address Picker */}
                  <div className="space-y-2 border-t pt-3">
                    <div className="flex items-center justify-between">
                      <h4 className="text-xs font-extrabold">{t.deliveryAddress}</h4>
                      <button
                        type="button"
                        onClick={() => setShowAddressForm((v) => !v)}
                        className="text-[11px] font-bold text-brand hover:underline"
                      >
                        {t.addAddress}
                      </button>
                    </div>

                    {addresses.length > 0 && (
                      <div className="space-y-1.5">
                        {addresses.map((addr) => (
                          <div
                            key={addr.id}
                            className={`flex items-start justify-between gap-2 rounded-xl border p-2.5 text-[11px] ${
                              selectedAddressId === addr.id ? "border-brand bg-brand-soft/45" : "bg-canvas/50"
                            }`}
                          >
                            <label className="flex flex-1 cursor-pointer items-start gap-2">
                              <input
                                type="radio"
                                name="drawer-delivery-address"
                                checked={selectedAddressId === addr.id}
                                onChange={() => setSelectedAddressId(addr.id)}
                                className="mt-0.5 accent-brand"
                              />
                              <span>
                                <strong className="block text-ink">
                                  {addr.district} — {addr.street}
                                </strong>
                                <span className="text-muted">
                                  {addr.building}
                                  {addr.floor ? ` · ${addr.floor}` : ""}
                                  {addr.apartment ? ` · ${addr.apartment}` : ""} · {addr.phone}
                                </span>
                              </span>
                            </label>
                            <button
                              type="button"
                              onClick={() => void handleDeleteAddress(addr.id)}
                              className="text-muted hover:text-danger"
                            >
                              <TrashIcon className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}

                    {showAddressForm && (
                      <form onSubmit={(e) => void handleSaveAddress(e)} className="space-y-2 rounded-xl border bg-canvas/70 p-3 text-xs">
                        <input required placeholder={t.district} className="min-h-9 w-full rounded-lg border bg-white px-2.5" value={addrDistrict} onChange={(e) => setAddrDistrict(e.target.value)} />
                        <input required placeholder={t.street} className="min-h-9 w-full rounded-lg border bg-white px-2.5" value={addrStreet} onChange={(e) => setAddrStreet(e.target.value)} />
                        <div className="grid grid-cols-3 gap-1.5">
                          <input required placeholder={t.building} className="min-h-9 rounded-lg border bg-white px-2" value={addrBuilding} onChange={(e) => setAddrBuilding(e.target.value)} />
                          <input placeholder={t.floor} className="min-h-9 rounded-lg border bg-white px-2" value={addrFloor} onChange={(e) => setAddrFloor(e.target.value)} />
                          <input placeholder={t.apartment} className="min-h-9 rounded-lg border bg-white px-2" value={addrApartment} onChange={(e) => setAddrApartment(e.target.value)} />
                        </div>
                        <input placeholder={t.landmark} className="min-h-9 w-full rounded-lg border bg-white px-2.5" value={addrLandmark} onChange={(e) => setAddrLandmark(e.target.value)} />
                        <input required dir="ltr" placeholder={t.phone} className="min-h-9 w-full rounded-lg border bg-white px-2.5" value={addrPhone} onChange={(e) => setAddrPhone(e.target.value)} />
                        <button type="submit" disabled={addrBusy} className="min-h-9 w-full rounded-lg bg-ink font-bold text-white disabled:opacity-50">
                          {t.saveAddress}
                        </button>
                      </form>
                    )}
                  </div>

                  {/* Payment Method */}
                  <div className="space-y-2 border-t pt-3 text-xs">
                    {freeDeliveryAt !== null && cartSubtotalNum < freeDeliveryAt && (
                      <div className="rounded-xl bg-safe-soft px-3 py-2 text-[11px] font-bold text-safe">
                        {lang === "ar"
                          ? `أضف ${(freeDeliveryAt - cartSubtotalNum).toFixed(2)} ج.م للحصول على توصيل مجاني!`
                          : `Add ${(freeDeliveryAt - cartSubtotalNum).toFixed(2)} EGP more for free delivery!`}
                      </div>
                    )}
                    {belowMinOrder && (
                      <div className="rounded-xl bg-brand-soft px-3 py-2 text-[11px] font-bold text-brand">
                        {lang === "ar"
                          ? `الحد الأدنى للطلب ${minOrderEgp.toFixed(2)} ج.م (ينقص ${(minOrderEgp - cartSubtotalNum).toFixed(2)} ج.م).`
                          : `Minimum order is ${minOrderEgp.toFixed(2)} EGP.`}
                      </div>
                    )}
                    <h4 className="font-extrabold">{t.paymentMethod}</h4>
                    <div className="space-y-1.5">
                      {(
                        [
                          ["cod", t.payCod, storeFlags.enable_cod],
                          ["instapay", t.payInstapay, storeFlags.enable_instapay],
                          ["wallet", t.payWallet, storeFlags.enable_instapay],
                        ] as const
                      )
                        .filter(([, , enabled]) => enabled)
                        .map(([code, label]) => (
                          <label
                            key={code}
                            className={`flex cursor-pointer items-center gap-2 rounded-xl border px-3 py-2 font-semibold ${
                              paymentMethod === code ? "border-brand bg-brand-soft/45 text-ink" : "bg-white text-muted"
                            }`}
                          >
                            <input
                              type="radio"
                              name="drawer-payment-method"
                              checked={paymentMethod === code}
                              onChange={() => setPaymentMethod(code)}
                              className="accent-brand"
                            />
                            <span>{label}</span>
                          </label>
                        ))}
                    </div>
                    {paymentMethod !== "cod" && (
                      <input
                        placeholder={t.paymentRefPlaceholder}
                        className="min-h-9 w-full rounded-lg border bg-white px-2.5 text-xs"
                        value={paymentReference}
                        onChange={(e) => setPaymentReference(e.target.value)}
                      />
                    )}
                  </div>
                </>
              )}
            </div>

            {token && householdId && cart && cart.items.length > 0 && (
              <div className="border-t bg-white p-4">
                <button
                  type="button"
                  disabled={checkoutBusy || !selectedAddressId || !storeIsOpen || belowMinOrder}
                  onClick={() => void handleCheckout()}
                  className="min-h-12 w-full rounded-xl bg-brand px-4 text-sm font-extrabold text-white shadow-sm hover:bg-brand-hover disabled:opacity-40"
                >
                  {!storeIsOpen
                    ? lang === "ar"
                      ? "المتجر مغلق مؤقتًا"
                      : "Store Closed"
                    : checkoutBusy
                      ? t.placingOrder
                      : `${t.confirmOrder} · ${cart.estimated_total_egp} ${t.egp}`}
                </button>
              </div>
            )}
            </aside>
          </div>,
          document.body,
        )}
    </div>
  );
}
