export type Lang = "ar" | "en";

const LANG_STORAGE_KEY = "foodwise_lang_v1";

export function loadStoredLang(): Lang {
  try {
    const raw = window.localStorage.getItem(LANG_STORAGE_KEY);
    return raw === "en" ? "en" : "ar";
  } catch {
    return "ar";
  }
}

export function saveStoredLang(lang: Lang): void {
  try {
    window.localStorage.setItem(LANG_STORAGE_KEY, lang);
  } catch {
    /* ignore storage quota errors */
  }
}

export function applyDocumentLang(lang: Lang): void {
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  document.title = lang === "ar" ? "FoodWise — مطبخك اليومي" : "FoodWise — Daily Kitchen";
}

export function pickLocalized(lang: Lang, ar: string | null | undefined, en: string | null | undefined): string {
  if (lang === "en") return en?.trim() || ar?.trim() || "";
  return ar?.trim() || en?.trim() || "";
}

export const ALLERGEN_LABELS_BY_LANG = {
  ar: {
    gluten: "الجلوتين",
    crustaceans: "القشريات",
    eggs: "البيض",
    fish: "السمك",
    peanuts: "الفول السوداني",
    soybeans: "فول الصويا",
    milk: "اللبن",
    tree_nuts: "المكسرات الشجرية",
    celery: "الكرفس",
    mustard: "الخردل",
    sesame: "السمسم",
    sulphites: "الكبريتيت",
    lupin: "الترمس",
    molluscs: "الرخويات",
  },
  en: {
    gluten: "Gluten",
    crustaceans: "Crustaceans",
    eggs: "Eggs",
    fish: "Fish",
    peanuts: "Peanuts",
    soybeans: "Soybeans",
    milk: "Milk",
    tree_nuts: "Tree nuts",
    celery: "Celery",
    mustard: "Mustard",
    sesame: "Sesame",
    sulphites: "Sulphites",
    lupin: "Lupin",
    molluscs: "Molluscs",
  },
} as const;

export function getAllergenLabel(code: keyof typeof ALLERGEN_LABELS_BY_LANG.ar, lang: Lang): string {
  return ALLERGEN_LABELS_BY_LANG[lang][code];
}

export function getStorageLabel(loc: "fridge" | "freezer" | "pantry", lang: Lang): string {
  if (lang === "en") {
    return loc === "fridge" ? "Fridge" : loc === "freezer" ? "Freezer" : "Pantry";
  }
  return loc === "fridge" ? "الثلاجة" : loc === "freezer" ? "الفريزر" : "خزانة الطعام";
}

export function getExpiryLabel(status: "valid" | "expired" | "unknown", lang: Lang): string {
  if (lang === "en") {
    return status === "valid" ? "Verified fresh" : status === "expired" ? "Expired" : "Unknown expiry";
  }
  return status === "valid" ? "صلاحية مؤكدة" : status === "expired" ? "منتهي الصلاحية" : "غير مؤكد";
}

export function getUnitLabel(unit: "g" | "ml" | "pcs", lang: Lang): string {
  if (lang === "en") {
    return unit === "g" ? "g" : unit === "ml" ? "ml" : "pcs";
  }
  return unit === "g" ? "جرام" : unit === "ml" ? "ملليلتر" : "قطعة";
}

export function getCuisineLabel(cuisine: string, lang: Lang): string {
  const key = cuisine.trim().toLowerCase();
  const map: Record<string, { ar: string; en: string }> = {
    egyptian: { ar: "مصري", en: "Egyptian" },
    lebanese: { ar: "لبناني", en: "Lebanese" },
    syrian: { ar: "سوري", en: "Syrian" },
    moroccan: { ar: "مغربي", en: "Moroccan" },
    tunisian: { ar: "تونسي", en: "Tunisian" },
    turkish: { ar: "تركي", en: "Turkish" },
    greek: { ar: "يوناني", en: "Greek" },
    italian: { ar: "إيطالي", en: "Italian" },
    indian: { ar: "هندي", en: "Indian" },
    mexican: { ar: "مكسيكي", en: "Mexican" },
    french: { ar: "فرنسي", en: "French" },
    spanish: { ar: "إسباني", en: "Spanish" },
    american: { ar: "أمريكي", en: "American" },
    british: { ar: "بريطاني", en: "British" },
    chinese: { ar: "صيني", en: "Chinese" },
    thai: { ar: "تايلاندي", en: "Thai" },
  };
  return map[key]?.[lang] ?? cuisine;
}

export const COPY = {
  ar: {
    brandSubtitle: "مطبخك اليومي",
    brandTagline: "مخزونك · وصفاتك · متجر البيت",
    loginBtn: "دخول",
    accountBtn: "حسابي",
    navCopilot: "المساعد",
    navPlan: "خطتي",
    navRecipes: "الوصفات",
    navStore: "المتجر",
    navShopping: "مشترياتي",
    navInventory: "مخزوني",
    navBarcode: "الباركود",
    serverWarming: "جاري تشغيل الخادم (قد يستغرق لحظات في أول زيارة)...",
    serverDown: "تعذّر الاتصال بالخادم حاليًا. حاول تحديث الصفحة بعد لحظات.",
    householdLoading: "جاري تحميل بيانات الأسرة...",
    householdError: "تعذر تحميل الأسرة. حاول تسجيل الدخول مرة أخرى.",
    sessionExpired: "انتهت صلاحية جلستك. سجّل الدخول مرة أخرى للمتابعة.",
    setupHouseholdPrompt: "أنشئ أسرتك لتفعيل حماية الحساسية والمخزون والشراء.",
    setupHouseholdCta: "إعداد الأسرة",
    householdProtectedPrefix: "أسرة",
    allergensProtected: "الحساسية المحمية:",
    noAllergensSaved: "لا توجد قيود حساسية مسجلة",
    edit: "تعديل",
    addAllergen: "إضافة حساسية",
    copilotLockTitle: "سجّل الدخول لاستخدام المساعد",
    copilotLockDesc: "المساعد الذكي متاح فقط للمستخدمين المسجلين لضمان حماية حساسيات أسرتك وربطه بمخزونك الفعلي.",
    copilotLockCta: "تسجيل الدخول أو إنشاء حساب",
    copilotSubtitle: "ابحث عن وصفة، قارن القيم الغذائية، أو أضف لمشترياتك.",
    copilotPlaceholder: "اسأل عن أكلة، أو أضف لمشترياتك...",
    send: "إرسال",
    searching: "جاري البحث...",
    search: "بحث",
    clearChat: "مسح المحادثة",
    compareSummary: "مقارنة القيم الغذائية لكل 100 جم",
    compare: "قارن",
    raw: "خام",
    cooked: "مطبوخ",
    recipesTitle: "الوصفات",
    recipesSubtitle: "ابحث باسم الأكلة أو بأي مكوّن متوفر لديك.",
    recipesPlaceholder: "ابحث عن وصفة (كشري، ملوخية، فول)...",
    all: "الكل",
    favorites: "المفضلة",
    cookedToday: "طبخناها",
    cookedDone: "طُبخت",
    hideUndoPrefix: "تم إخفاء",
    undo: "تراجع",
    detailsAndSteps: "التفاصيل والخطوات",
    safeForAllergy: "آمن لحساسيتك",
    checkIngredients: "راجع المكونات",
    whoIsEating: "مين هياكل الوجبة؟",
    wholeHousehold: "الأسرة بالكامل",
    manageFamily: "إدارة الأسرة",
    estimatedServings: "تقدير الحصص:",
    activeProtection: "الحماية المفعّلة:",
    noMealAllergies: "لا توجد حساسيات لهذه الوجبة",
    infantNotice: "تنبيه للرضّع: تجنّب العسل تحت عمر سنة، وقلّل الملح والسكر.",
    shoppingTitle: "مشترياتي",
    shoppingSubtitle: "اكتب الأصناف أو اضغط الميكروفون لإضافتها بسرعة.",
    shoppingPlaceholder: "أضف صنفًا أو تحدث بطلباتك...",
    add: "إضافة",
    copy: "نسخ",
    share: "مشاركة",
    shopInStore: "اطلب من المتجر",
    storeTitle: "المتجر",
    storeSubtitle: "اطلب احتياجات بيتك مباشرة مع حجز فوري للمخزون الموثق.",
    storeSearchPlaceholder: "ابحث عن منتج أو ماركة...",
    addToCart: "أضف للسلة",
    inStock: "متاح",
    discount: "خصم",
    cartTitle: "سلة الشراء",
    cartEmpty: "سلتك فارغة حاليًا. أضف منتجات من المتجر.",
    subtotal: "المجموع الفرعي",
    deliveryFee: "رسوم التوصيل",
    total: "الإجمالي المطلوب",
    egp: "ج.م",
    deliveryAddress: "عنوان التوصيل",
    addAddress: "إضافة عنوان جديد",
    district: "المنطقة / الحي",
    street: "الشارع",
    building: "رقم العمارة",
    floor: "الدور",
    apartment: "الشقة",
    landmark: "علامة مميزة",
    phone: "رقم الموبايل",
    saveAddress: "حفظ العنوان",
    paymentMethod: "طريقة الدفع",
    payCod: "الدفع عند الاستلام (COD)",
    payInstapay: "إنستا باي (InstaPay)",
    payWallet: "محفظة إلكترونية",
    paymentRefPlaceholder: "رقم مرجع التحويل (اختياري)",
    confirmOrder: "تأكيد الطلب الآن",
    placingOrder: "جاري تأكيد الطلب...",
    orderConfirmed: "تم تأكيد طلبك وحجز المنتجات بنجاح!",
    orderNumber: "رقم الطلب:",
    productsTab: "المنتجات",
    myOrders: "طلباتي",
    viewCart: "عرض السلة",
    closeCart: "إغلاق السلة",
    syncOrderToPantry: "استلمت الطلب — أضف الأصناف لمخزوني",
    syncingOrderToPantry: "جاري الإضافة للمخزون...",
    orderSyncedToPantry: "أُضيف لمخزونك",
    autoSyncLabel: "إضافة تلقائية لمخزوني عند تحديد «تم الشراء»",
    noOrders: "لا توجد طلبات سابقة بعد.",
    signInToCheckout: "سجّل الدخول وأنشئ أسرتك لإتمام الطلب من المتجر.",
    createHouseholdToCheckout: "أنشئ أسرتك من صفحة الحساب لإتمام الطلب.",
    orderStatus: {
      pending: "بانتظار تأكيد المخزن",
      confirmed: "تم استلام الطلب من المخزن",
      picking: "قيد التحضير والتغليف",
      packed: "تم التغليف — جاهز للتوصيل",
      out_for_delivery: "مع المندوب في الطريق إليك",
      delivered: "تم التسليم بنجاح",
      delivery_failed: "تعذّر التسليم",
      cancelled: "ملغي",
    },
    currencyLabel: "ج.م",
    barcodeTitle: "الباركود",
    barcodeSubtitle: "امسح العبوة أو أدخل رقمها لعرض المكونات وتصريحات الحساسية.",
    inventoryTitle: "مخزوني",
    inventorySubtitle: "اختر مكوّنًا وحدد الكمية ومكان التخزين.",
    footer: "Created by Mostafa Eltaweel · FoodWise",
  },
  en: {
    brandSubtitle: "Daily Kitchen",
    brandTagline: "Pantry · Recipes · Grocery Store",
    loginBtn: "Sign in",
    accountBtn: "Account",
    navCopilot: "Assistant",
    navPlan: "Meal Plan",
    navRecipes: "Recipes",
    navStore: "Store",
    navShopping: "Shopping",
    navInventory: "Pantry",
    navBarcode: "Barcode",
    serverWarming: "Starting server (first visit may take a moment)...",
    serverDown: "Unable to reach the server right now. Please refresh in a moment.",
    householdLoading: "Loading household details...",
    householdError: "Could not load household. Please sign in again.",
    sessionExpired: "Your session has expired. Please sign in again to continue.",
    setupHouseholdPrompt: "Create your household to enable allergy safety, pantry, and checkout.",
    setupHouseholdCta: "Set up household",
    householdProtectedPrefix: "Household",
    allergensProtected: "Protected allergens:",
    noAllergensSaved: "No allergen rules saved",
    edit: "Edit",
    addAllergen: "Add allergy",
    copilotLockTitle: "Sign in to use the Assistant",
    copilotLockDesc: "The AI kitchen assistant is strictly available to signed-in users so your household allergies and pantry stay protected.",
    copilotLockCta: "Sign in or create account",
    copilotSubtitle: "Find recipes, compare nutrition, or add to your shopping list.",
    copilotPlaceholder: "Ask for a meal, or add to your shopping list...",
    send: "Send",
    searching: "Searching...",
    search: "Search",
    clearChat: "Clear chat",
    compareSummary: "Compare nutrition per 100g",
    compare: "Compare",
    raw: "Raw",
    cooked: "Cooked",
    recipesTitle: "Recipes",
    recipesSubtitle: "Search by dish name or any ingredient in your kitchen.",
    recipesPlaceholder: "Search a recipe (koshary, molokhia, ful)...",
    all: "All",
    favorites: "Favorites",
    cookedToday: "Cooked it",
    cookedDone: "Cooked",
    hideUndoPrefix: "Hidden",
    undo: "Undo",
    detailsAndSteps: "Details & steps",
    safeForAllergy: "Allergy-safe",
    checkIngredients: "Check ingredients",
    whoIsEating: "Who is eating?",
    wholeHousehold: "Whole household",
    manageFamily: "Manage family",
    estimatedServings: "Est. servings:",
    activeProtection: "Active shield:",
    noMealAllergies: "No allergies for this meal",
    infantNotice: "Infant safety: avoid honey under 1 year, minimize salt & sugar.",
    shoppingTitle: "Shopping List",
    shoppingSubtitle: "Type items or tap the microphone to add them quickly.",
    shoppingPlaceholder: "Add an item or speak your list...",
    add: "Add",
    copy: "Copy",
    share: "Share",
    shopInStore: "Shop in store",
    storeTitle: "Store",
    storeSubtitle: "Order household groceries with verified stock reservation.",
    storeSearchPlaceholder: "Search products or brands...",
    addToCart: "Add to cart",
    inStock: "in stock",
    discount: "OFF",
    cartTitle: "Your Cart",
    cartEmpty: "Your cart is empty. Add products from the store.",
    subtotal: "Subtotal",
    deliveryFee: "Delivery fee",
    total: "Total payable",
    egp: "EGP",
    deliveryAddress: "Delivery Address",
    addAddress: "Add new address",
    district: "District",
    street: "Street",
    building: "Building",
    floor: "Floor",
    apartment: "Apartment",
    landmark: "Landmark",
    phone: "Mobile phone",
    saveAddress: "Save address",
    paymentMethod: "Payment Method",
    payCod: "Cash on Delivery (COD)",
    payInstapay: "InstaPay",
    payWallet: "Mobile Wallet",
    paymentRefPlaceholder: "Transfer reference (optional)",
    confirmOrder: "Place order now",
    placingOrder: "Placing order...",
    orderConfirmed: "Order confirmed and stock reserved!",
    orderNumber: "Order #:",
    productsTab: "Products",
    myOrders: "My Orders",
    viewCart: "View Cart",
    closeCart: "Close cart",
    syncOrderToPantry: "Order received — Add to Pantry",
    syncingOrderToPantry: "Adding to pantry...",
    orderSyncedToPantry: "Synced to Pantry",
    autoSyncLabel: "Auto-add to Pantry when marked Bought",
    noOrders: "No previous orders yet.",
    signInToCheckout: "Sign in and set up your household to place an order.",
    createHouseholdToCheckout: "Create your household in Account to place an order.",
    orderStatus: {
      pending: "Awaiting store confirmation",
      confirmed: "Received by warehouse",
      picking: "Preparing & packing",
      packed: "Packed — ready for delivery",
      out_for_delivery: "Out for delivery",
      delivered: "Delivered",
      delivery_failed: "Delivery failed",
      cancelled: "Cancelled",
    },
    currencyLabel: "EGP",
    barcodeTitle: "Barcode",
    barcodeSubtitle: "Scan a package or enter its EAN to check ingredients & allergens.",
    inventoryTitle: "Pantry",
    inventorySubtitle: "Choose an ingredient, quantity, and storage location.",
    footer: "Created by Mostafa Eltaweel · FoodWise",
  },
} as const;
