import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type CartOut,
  type CustomerAddress,
  type OrderOut,
  type PaymentMethod,
  type PublicStore,
  type StorefrontOffer,
} from "./lib/api";
import { COPY, pickLocalized, type Lang } from "./lib/i18n";
import {
  CheckCircleIcon,
  PlusIcon,
  SearchIcon,
  ShoppingBagIcon,
  StoreIcon,
  TrashIcon,
} from "./components/Icons";

export function StorefrontPanel({
  lang,
  token,
  householdId,
  initialQuery,
  onConsumeInitialQuery,
  onCartCountChange,
  onOpenAccount,
}: {
  lang: Lang;
  token: string | null;
  householdId: string | null;
  initialQuery: string | null;
  onConsumeInitialQuery: () => void;
  onCartCountChange: (count: number) => void;
  onOpenAccount: () => void;
}) {
  const t = COPY[lang];
  const [stores, setStores] = useState<PublicStore[]>([]);
  const [selectedStoreId, setSelectedStoreId] = useState<string | null>(null);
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
  const [error, setError] = useState<string | null>(null);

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
      onConsumeInitialQuery();
    }
    void loadOffers(selectedStoreId, seed, activeCategory);
  }, [selectedStoreId, initialQuery]);

  useEffect(() => {
    if (!token || !householdId || !selectedStoreId) {
      setCart(null);
      onCartCountChange(0);
      return;
    }
    let cancelled = false;
    Promise.all([
      api.cart(householdId, selectedStoreId, token).catch(() => null),
      api.addresses(householdId, token).catch(() => [] as CustomerAddress[]),
      api.orders(householdId, token).catch(() => [] as OrderOut[]),
    ]).then(([cartRes, addrRes, orderRes]) => {
      if (cancelled) return;
      if (cartRes) {
        setCart(cartRes);
        onCartCountChange(cartRes.items.reduce((sum, item) => sum + item.qty, 0));
      }
      setAddresses(addrRes);
      if (addrRes.length > 0) {
        setSelectedAddressId((prev) => prev && addrRes.some((a) => a.id === prev) ? prev : addrRes[0].id);
      } else {
        setShowAddressForm(true);
      }
      setOrders(orderRes);
    });
    return () => {
      cancelled = true;
    };
  }, [token, householdId, selectedStoreId]);

  const selectedStore = stores.find((s) => s.id === selectedStoreId) ?? null;
  const cartQtyByOffer = new Map((cart?.items ?? []).map((item) => [item.store_offer_id, item.qty]));

  const updateQty = async (storeOfferId: string, nextQty: number) => {
    if (!token || !householdId || !selectedStoreId) {
      setError(token ? t.createHouseholdToCheckout : t.signInToCheckout);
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

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    if (!selectedStoreId) return;
    void loadOffers(selectedStoreId, query.trim(), activeCategory);
  };

  return (
    <div className="fw-enter mx-auto w-full max-w-6xl space-y-6">
      {/* Header & Store Search */}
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
          {selectedStore && (
            <span className="rounded-full bg-surface-subtle px-3.5 py-1.5 text-xs font-bold text-ink">
              {t.deliveryFee}: {selectedStore.delivery_fee_egp} {t.egp}
            </span>
          )}
        </div>

        <form onSubmit={handleSearch} className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5">
          <span className="flex h-10 w-9 shrink-0 items-center justify-center text-brand/80" aria-hidden="true">
            <SearchIcon className="h-4.5 w-4.5" />
          </span>
          <input
            className="fw-bare-input min-h-10 min-w-0 flex-1 px-1 text-sm text-ink placeholder:text-muted/80 sm:text-base"
            placeholder={t.storeSearchPlaceholder}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button
            type="submit"
            disabled={loadingOffers}
            className="min-h-10 shrink-0 rounded-xl bg-brand px-5 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
          >
            {loadingOffers ? t.searching : t.search}
          </button>
        </form>

        {categories.length > 0 && (
          <div className="flex items-center gap-2 overflow-x-auto pb-1 whitespace-nowrap">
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
                {cat}
              </button>
            ))}
          </div>
        )}
      </section>

      {error && (
        <div className="rounded-2xl border border-danger/25 bg-danger-soft px-4 py-3 text-sm font-semibold text-danger">
          {error}
        </div>
      )}

      {confirmedOrder && (
        <div className="fw-celebrate rounded-3xl border border-safe/35 bg-safe-soft p-5 sm:p-6">
          <div className="flex flex-wrap items-center gap-3">
            <CheckCircleIcon className="h-6 w-6 text-safe" />
            <div>
              <h3 className="text-base font-extrabold text-safe">{t.orderConfirmed}</h3>
              <p className="text-xs font-semibold text-ink">
                {t.orderNumber} <span className="font-mono">{confirmedOrder.order_number}</span> · {t.total}:{" "}
                <strong>{confirmedOrder.payable_total_egp} {t.egp}</strong>
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Main Split: Offers Grid + Cart/Checkout Sidebar */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="space-y-4">
          {loadingOffers && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 6 }, (_, i) => (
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
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {offers.map((offer) => {
                const qtyInCart = cartQtyByOffer.get(offer.store_offer_id) ?? 0;
                const hasMarkdown = Number(offer.markdown_pct) > 0;
                const name = pickLocalized(lang, offer.product.name_ar, offer.product.name_en);
                const busy = cartBusyId === offer.store_offer_id;
                return (
                  <article key={offer.store_offer_id} className="fw-card-interactive flex flex-col overflow-hidden">
                    <div className="relative flex h-44 items-center justify-center bg-white p-3">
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
                        <span className="absolute top-2.5 right-2.5 rounded-full bg-danger px-2.5 py-0.5 text-[11px] font-bold text-white">
                          -{offer.markdown_pct}%
                        </span>
                      )}
                    </div>
                    <div className="flex flex-1 flex-col justify-between gap-3 border-t bg-canvas/35 p-4">
                      <div className="space-y-1">
                        <h3 className="line-clamp-2 text-sm font-extrabold text-ink">{name}</h3>
                        {offer.product.brand && (
                          <p className="text-[11px] font-medium text-muted">{offer.product.brand}</p>
                        )}
                      </div>
                      <div className="space-y-2.5">
                        <div className="flex items-baseline justify-between gap-2">
                          <div className="flex items-baseline gap-1.5">
                            <span className="text-base font-extrabold text-brand">
                              {offer.sell_price_egp} {t.egp}
                            </span>
                            {hasMarkdown && (
                              <span className="text-xs text-muted line-through">
                                {offer.price_egp}
                              </span>
                            )}
                          </div>
                          <span className="text-[11px] font-semibold text-safe">
                            {offer.sellable_qty} {t.inStock}
                          </span>
                        </div>

                        {qtyInCart > 0 ? (
                          <div className="flex items-center justify-between rounded-xl border border-brand/30 bg-white p-1">
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void updateQty(offer.store_offer_id, qtyInCart - 1)}
                              className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-soft font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
                            >
                              −
                            </button>
                            <span className="text-sm font-extrabold text-ink">{qtyInCart}</span>
                            <button
                              type="button"
                              disabled={busy || qtyInCart >= offer.sellable_qty}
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

        {/* Cart & Checkout Column */}
        <aside className="space-y-4">
          <section className="fw-card sticky top-20 space-y-4 p-5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ShoppingBagIcon className="h-5 w-5 text-brand" />
                <h3 className="text-base font-extrabold">{t.cartTitle}</h3>
              </div>
              {cart && cart.items.length > 0 && (
                <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-bold text-brand">
                  {cart.items.reduce((sum, i) => sum + i.qty, 0)}
                </span>
              )}
            </div>

            {!token || !householdId ? (
              <div className="space-y-3 rounded-2xl bg-canvas p-4 text-center text-xs text-muted">
                <p>{!token ? t.signInToCheckout : t.createHouseholdToCheckout}</p>
                <button
                  type="button"
                  onClick={onOpenAccount}
                  className="min-h-10 w-full rounded-xl bg-brand px-4 font-bold text-white hover:bg-brand-hover"
                >
                  {!token ? t.loginBtn : t.setupHouseholdCta}
                </button>
              </div>
            ) : !cart || cart.items.length === 0 ? (
              <p className="rounded-2xl bg-canvas p-4 text-center text-xs text-muted">{t.cartEmpty}</p>
            ) : (
              <>
                <ul className="divide-y">
                  {cart.items.map((item) => (
                    <li key={item.id} className="flex items-center justify-between gap-2 py-2.5 text-xs">
                      <div className="min-w-0 flex-1">
                        <p className="truncate font-bold text-ink">{pickLocalized(lang, item.name_ar, item.name_en)}</p>
                        <p className="text-muted">
                          {item.qty} × {item.sell_price_egp} {t.egp}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="font-extrabold text-ink">{item.line_total_egp}</span>
                        <button
                          type="button"
                          aria-label="remove"
                          onClick={() => void updateQty(item.store_offer_id, 0)}
                          className="flex h-7 w-7 items-center justify-center rounded-lg border text-muted hover:text-danger"
                        >
                          <TrashIcon className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>

                <div className="space-y-1.5 border-t pt-3 text-xs">
                  <div className="flex justify-between text-muted">
                    <span>{t.subtotal}</span>
                    <span className="font-bold text-ink">{cart.subtotal_egp} {t.egp}</span>
                  </div>
                  <div className="flex justify-between text-muted">
                    <span>{t.deliveryFee}</span>
                    <span className="font-bold text-ink">{cart.delivery_fee_egp} {t.egp}</span>
                  </div>
                  <div className="flex justify-between border-t pt-2 text-sm font-extrabold text-ink">
                    <span>{t.total}</span>
                    <span className="text-brand">{cart.estimated_total_egp} {t.egp}</span>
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
                              name="delivery-address"
                              checked={selectedAddressId === addr.id}
                              onChange={() => setSelectedAddressId(addr.id)}
                              className="mt-0.5 accent-brand"
                            />
                            <span>
                              <strong className="block text-ink">{addr.district} — {addr.street}</strong>
                              <span className="text-muted">
                                {addr.building}{addr.floor ? ` · ${addr.floor}` : ""}{addr.apartment ? ` · ${addr.apartment}` : ""} · {addr.phone}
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
                  <h4 className="font-extrabold">{t.paymentMethod}</h4>
                  <div className="space-y-1.5">
                    {(
                      [
                        ["cod", t.payCod],
                        ["instapay", t.payInstapay],
                        ["wallet", t.payWallet],
                      ] as const
                    ).map(([code, label]) => (
                      <label
                        key={code}
                        className={`flex cursor-pointer items-center gap-2 rounded-xl border px-3 py-2 font-semibold ${
                          paymentMethod === code ? "border-brand bg-brand-soft/45 text-ink" : "bg-white text-muted"
                        }`}
                      >
                        <input
                          type="radio"
                          name="payment-method"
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

                <button
                  type="button"
                  disabled={checkoutBusy || !selectedAddressId}
                  onClick={() => void handleCheckout()}
                  className="min-h-11 w-full rounded-xl bg-brand px-4 text-sm font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-40"
                >
                  {checkoutBusy ? t.placingOrder : `${t.confirmOrder} · ${cart.estimated_total_egp} ${t.egp}`}
                </button>
              </>
            )}
          </section>
        </aside>
      </div>

      {/* Order History */}
      {token && householdId && (
        <section className="fw-card space-y-4 p-5 sm:p-6">
          <h3 className="text-lg font-extrabold">{t.myOrders} ({orders.length})</h3>
          {orders.length === 0 ? (
            <p className="text-sm text-muted">{t.noOrders}</p>
          ) : (
            <div className="space-y-3">
              {orders.map((order) => (
                <article key={order.id} className="rounded-2xl border bg-canvas/55 p-4 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-extrabold text-ink">{order.order_number}</span>
                      <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-[11px] font-bold text-brand">
                        {t.orderStatus[order.status]}
                      </span>
                      <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-semibold text-muted border">
                        {order.payment_method.toUpperCase()}
                      </span>
                    </div>
                    <strong className="text-brand">{order.payable_total_egp} {t.egp}</strong>
                  </div>
                  {order.items.length > 0 && (
                    <p className="mt-2 text-xs text-muted">
                      {order.items
                        .map((item) => `${pickLocalized(lang, item.name_ar, item.name_en)} × ${item.qty}`)
                        .join(" · ")}
                    </p>
                  )}
                </article>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
