import { Suspense, lazy, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import type { Session } from "@supabase/supabase-js";
import type { Html5Qrcode as Html5QrcodeInstance } from "html5-qrcode";
import {
  api,
  ApiError,
  DEFAULT_STORE_FEATURE_FLAGS,
  type AllergenCode,
  type BarcodeResult,
  type CanonicalUnit,
  type ComparisonMetric,
  type ConsumptionLog,
  type CopilotAnswer,
  type DietaryConstraint,
  type Household,
  type HouseholdMemberProfile,
  type Ingredient,
  type InventoryBatch,
  type NotificationEntry,
  type PreparationState,
  type Product,
  type ProductPrice,
  type PublicStore,
  type RecipeHit,
  type RecipeSearchResult,
  type StaffMembership,
  type StorageLocation,
  type TargetScope,
  type UserProfile,
} from "./lib/api";
import { FamilyHubPanel } from "./FamilyHubPanel";
import { FeedbackModal } from "./components/FeedbackModal";
import { NotificationsDrawer } from "./components/NotificationsDrawer";
import { installGlobalErrorReporting } from "./components/ErrorBoundary";
import { getAllowedPortals } from "./lib/rbac";
import type { StorefrontView } from "./StorefrontPanel";

const AdminPortal = lazy(() => import("./AdminPortal").then((m) => ({ default: m.AdminPortal })));
const PickerPortal = lazy(() => import("./PickerPortal").then((m) => ({ default: m.PickerPortal })));
const DispatchPortal = lazy(() =>
  import("./DispatchPortal").then((m) => ({ default: m.DispatchPortal })),
);
const DriverPortal = lazy(() =>
  import("./DriverPortal").then((m) => ({ default: m.DriverPortal })),
);
const PosPortal = lazy(() =>
  import("./PosPortal").then((m) => ({ default: m.PosPortal })),
);
const MealPlannerPanel = lazy(() =>
  import("./MealPlannerPanel").then((m) => ({ default: m.MealPlannerPanel })),
);
const StorefrontPanel = lazy(() =>
  import("./StorefrontPanel").then((m) => ({ default: m.StorefrontPanel })),
);
const portalLoadingFallback = (
  <div className="mx-auto max-w-4xl p-8">
    <div className="fw-skeleton h-48 w-full rounded-3xl" />
  </div>
);
import {
  ALLERGEN_LABELS_BY_LANG,
  COPY,
  applyDocumentLang,
  getAllergenLabel,
  getCuisineLabel,
  getExpiryLabel,
  getStorageLabel,
  getUnitLabel,
  loadStoredLang,
  pickLocalized,
  saveStoredLang,
  type Lang,
} from "./lib/i18n";
import {
  ShoppingListPanel,
  buildShoppingNeedItem,
  loadShoppingNeeds,
  saveShoppingNeeds,
  type NewShoppingNeedInput,
  type ShoppingNeedItem,
} from "./ShoppingListPanel";
import {
  isExplicitShoppingCommandForCopilot,
  parseShoppingConversationTurn,
  useArabicVoiceInput,
} from "./lib/voiceAndShoppingNlp";
import {
  ArchiveBoxIcon,
  BarcodeScanIcon,
  BookOpenIcon,
  CameraIcon,
  CheckCircleIcon,
  ChefHatIcon,
  CloseIcon,
  HeartIcon,
  InlineVoiceMicButton,
  LockIcon,
  SearchIcon,
  ShieldCheckIcon,
  ShoppingBagIcon,
  SparklessChatIcon,
  StoreIcon,
  ThumbsDownIcon,
  UserIcon,
} from "./components/Icons";
import { supabase } from "./lib/supabase";

type Tab = "copilot" | "plan" | "search" | "store" | "shopping" | "inventory" | "barcode" | "account";
type HouseholdLoadState = "idle" | "loading" | "ready" | "error";
type AuthMode = "sign-in" | "sign-up" | "forgot";
type AuthBannerState = { tone: "danger" | "ok" | "warn"; text: string };

interface BarcodeInventoryPrefill {
  product?: Product | null;
  barcode?: string | null;
  suggestedName?: string;
  suggestedQuantity?: string;
}

const ALLERGEN_LABELS: Record<AllergenCode, string> = {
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
};

const ALLERGEN_CODES = Object.keys(ALLERGEN_LABELS) as AllergenCode[];

const STORAGE_LABELS: Record<StorageLocation, string> = {
  fridge: "الثلاجة",
  freezer: "الفريزر",
  pantry: "خزانة الطعام",
};

const UNIT_LABELS: Record<CanonicalUnit, string> = {
  g: "جرام",
  ml: "ملليلتر",
  pcs: "قطعة",
};

const RECIPE_CUISINES = [
  { value: "egyptian", label: "مصري" },
  { value: "syrian", label: "سوري" },
  { value: "moroccan", label: "مغربي" },
  { value: "tunisian", label: "تونسي" },
  { value: "turkish", label: "تركي" },
  { value: "greek", label: "يوناني" },
  { value: "italian", label: "إيطالي" },
  { value: "spanish", label: "إسباني" },
  { value: "mexican", label: "مكسيكي" },
  { value: "british", label: "بريطاني" },
];

const SAMPLE_EGYPTIAN_BARCODES = [
  { code: "6221007032700", label: "سيريلاك نستله" },
  { code: "6221033177239", label: "مايونيز هاينز" },
  { code: "6221031497933", label: "شيبس ليز" },
];

function arabicTimeGreeting(): string {
  const hour = new Date().getHours();
  return hour < 12 ? "صباح الخير" : "مساء الخير";
}

function householdErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return "إضافة قيود الحساسية متاحة لمالك الأسرة فقط.";
    if (error.status === 409) return "قيد الحساسية هذا مسجل بالفعل.";
    if (error.status === 422) return "راجع البيانات المدخلة ثم حاول مرة أخرى.";
  }
  return "تعذر حفظ البيانات الآن. تحقق من اتصالك وحاول مرة أخرى.";
}

function inventoryErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return "ليس لديك صلاحية إدارة مخزون الأسرة.";
    if (error.status === 409) return "تعذر الخصم؛ تحقق من صلاحية المادة والكمية المتاحة.";
    if (error.status === 422) return "تعذر الحساب بهذه الوحدة أو بهذه البيانات. راجع الكمية والوحدة.";
  }
  return "تعذر تنفيذ الطلب الآن. تحقق من اتصالك وحاول مرة أخرى.";
}

function formatDate(date: string | null): string {
  if (!date) return "غير مسجل";
  const [year, month, day] = date.split("-");
  return year && month && day ? `${day}/${month}/${year}` : date;
}

function Banner({ tone, children }: { tone: "warn" | "danger" | "ok"; children: React.ReactNode }) {
  const cls =
    tone === "danger"
      ? "bg-danger-soft text-danger border-danger/25"
      : tone === "ok"
        ? "bg-safe-soft text-safe border-safe/25"
        : "bg-brand-soft text-brand border-brand/25";
  return <div className={`rounded-2xl border px-4 py-3.5 text-sm leading-relaxed ${cls}`}>{children}</div>;
}

function useBackendWarmup() {
  const [state, setState] = useState<"warming" | "ready" | "down">("warming");
  useEffect(() => {
    let cancelled = false;
    (async () => {
      for (let i = 0; i < 6; i++) {
        try {
          await api.health();
          if (!cancelled) setState("ready");
          return;
        } catch {
          await new Promise((r) => setTimeout(r, 5000));
        }
      }
      if (!cancelled) setState("down");
    })();
    return () => {
      cancelled = true;
    };
  }, []);
  return state;
}

function authErrorMessage(message: string): string {
  const normalized = message.toLowerCase();
  if (normalized.includes("invalid login credentials")) return "البريد الإلكتروني أو كلمة المرور غير صحيحة.";
  if (normalized.includes("email not confirmed")) {
    return "لم يتم تأكيد بريدك الإلكتروني بعد. افتح رسالة التأكيد أو اضغط «إعادة إرسال رسالة التأكيد».";
  }
  if (normalized.includes("already registered") || normalized.includes("user exists")) {
    return "هذا البريد مرتبط بحساب بالفعل. اختر تسجيل الدخول.";
  }
  if (normalized.includes("same password") || normalized.includes("different from the old password")) {
    return "اختر كلمة مرور جديدة مختلفة عن كلمة المرور الحالية.";
  }
  if (normalized.includes("password") && (normalized.includes("weak") || normalized.includes("short"))) {
    return "كلمة المرور لا تحقق الحد الأدنى المطلوب. استخدم 8 أحرف على الأقل.";
  }
  if (normalized.includes("rate limit") || normalized.includes("too many requests")) {
    return "محاولات كثيرة خلال وقت قصير. انتظر قليلًا ثم حاول مرة أخرى.";
  }
  return "تعذر إكمال الطلب. راجع البيانات أو حاول مرة أخرى بعد قليل.";
}

function mapShoppingUnitToCanonical(rawUnit: string, rawQty: string): { qty: string; unit: CanonicalUnit } | null {
  const num = Number(rawQty);
  const baseQty = Number.isFinite(num) && num > 0 ? num : 1;
  const u = rawUnit.trim().toLowerCase();
  if (u === "كجم" || u === "كيلو" || u === "kg") return { qty: (baseQty * 1000).toFixed(3), unit: "g" };
  if (u === "جرام" || u === "جم" || u === "g") return { qty: baseQty.toFixed(3), unit: "g" };
  if (u === "لتر" || u === "l") return { qty: (baseQty * 1000).toFixed(3), unit: "ml" };
  if (u === "ملليلتر" || u === "مل" || u === "ml") return { qty: baseQty.toFixed(3), unit: "ml" };
  if (["عبوة", "قطعة", "كرتونة", "ربطة", "pack", "pcs", "piece", "carton", "bunch", ""].includes(u)) {
    return { qty: baseQty.toFixed(3), unit: "pcs" };
  }
  return null;
}

function todayCairoIso(): string {
  try {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Africa/Cairo",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());
  } catch {
    return new Date().toISOString().slice(0, 10);
  }
}

function AuthBox({
  lang = "ar",
  session,
  isPasswordRecovery,
  authBanner,
  onClearAuthBanner,
  onRecoveryComplete,
}: {
  lang?: Lang;
  session: Session | null;
  isPasswordRecovery: boolean;
  authBanner: AuthBannerState | null;
  onClearAuthBanner: () => void;
  onRecoveryComplete: (message: string) => void;
}) {
  const isEn = lang === "en";
  const [mode, setMode] = useState<AuthMode>("sign-in");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmNewPassword, setConfirmNewPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [resendBusy, setResendBusy] = useState(false);
  const [resendEmail, setResendEmail] = useState<string | null>(null);
  const [showRepeatedSignupActions, setShowRepeatedSignupActions] = useState(false);
  const [feedback, setFeedback] = useState<AuthBannerState | null>(null);
  const [passwordChangeFeedback, setPasswordChangeFeedback] = useState<AuthBannerState | null>(null);

  const switchMode = (nextMode: AuthMode) => {
    setMode(nextMode);
    setFeedback(null);
    setShowRepeatedSignupActions(false);
    setResendEmail(null);
    onClearAuthBanner();
  };

  const handleResendConfirmation = async (targetEmail: string) => {
    if (!supabase || !targetEmail.trim()) return;
    setResendBusy(true);
    setFeedback(null);
    try {
      const { error } = await supabase.auth.resend({
        type: "signup",
        email: targetEmail.trim(),
        options: { emailRedirectTo: window.location.origin },
      });
      if (error) {
        setFeedback({ tone: "danger", text: authErrorMessage(error.message) });
      } else {
        setFeedback({
          tone: "ok",
          text: "أعدنا إرسال رسالة التأكيد إلى بريدك الإلكتروني. راجع الوارد أو مجلد الرسائل غير المرغوب فيها.",
        });
      }
    } catch {
      setFeedback({ tone: "danger", text: "تعذر إعادة إرسال الرسالة الآن. حاول بعد قليل." });
    } finally {
      setResendBusy(false);
    }
  };

  const handlePasswordUpdate = async (event: FormEvent<HTMLFormElement>, isRecovery: boolean) => {
    event.preventDefault();
    if (isRecovery) {
      setFeedback(null);
    } else {
      setPasswordChangeFeedback(null);
    }
    if (!supabase) {
      const errState: AuthBannerState = { tone: "danger", text: "إعداد تسجيل الدخول غير مكتمل حاليًا." };
      if (isRecovery) setFeedback(errState);
      else setPasswordChangeFeedback(errState);
      return;
    }
    if (newPassword.length < 8) {
      const errState: AuthBannerState = { tone: "danger", text: "استخدم كلمة مرور من 8 أحرف على الأقل." };
      if (isRecovery) setFeedback(errState);
      else setPasswordChangeFeedback(errState);
      return;
    }
    if (newPassword !== confirmNewPassword) {
      const errState: AuthBannerState = { tone: "danger", text: "كلمتا المرور غير متطابقتين." };
      if (isRecovery) setFeedback(errState);
      else setPasswordChangeFeedback(errState);
      return;
    }

    setBusy(true);
    try {
      const { error } = await supabase.auth.updateUser({ password: newPassword });
      if (error) {
        const errState: AuthBannerState = { tone: "danger", text: authErrorMessage(error.message) };
        if (isRecovery) setFeedback(errState);
        else setPasswordChangeFeedback(errState);
      } else {
        setNewPassword("");
        setConfirmNewPassword("");
        if (isRecovery) {
          onRecoveryComplete("تم تحديث كلمة المرور بنجاح.");
        } else {
          setPasswordChangeFeedback({ tone: "ok", text: "تم تحديث كلمة المرور بنجاح." });
        }
      }
    } catch {
      const errState: AuthBannerState = { tone: "danger", text: "تعذر تحديث كلمة المرور الآن. حاول مرة أخرى." };
      if (isRecovery) setFeedback(errState);
      else setPasswordChangeFeedback(errState);
    } finally {
      setBusy(false);
    }
  };

  // Flow A: Password recovery link clicked from email
  if (isPasswordRecovery) {
    return (
      <section className="fw-card mx-auto w-full max-w-xl space-y-5 p-6 sm:p-8">
        <div className="space-y-1.5">
          <h2 className="text-2xl font-extrabold">{isEn ? "Set New Password" : "تعيين كلمة مرور جديدة"}</h2>
          <p className="text-sm text-muted">
            {isEn ? "Choose a strong password (at least 8 characters)." : "اختر كلمة مرور جديدة قوية لحسابك (8 أحرف على الأقل)."}
          </p>
        </div>
        {authBanner && <Banner tone={authBanner.tone}>{authBanner.text}</Banner>}
        <form onSubmit={(event) => void handlePasswordUpdate(event, true)} className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="recovery-new-password" className="block text-sm font-bold">
              {isEn ? "New password" : "كلمة المرور الجديدة"}
            </label>
            <div className="flex gap-2">
              <input
                id="recovery-new-password"
                type={showPassword ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                className="min-h-12 min-w-0 flex-1 rounded-xl border bg-white px-4"
                placeholder={isEn ? "At least 8 characters" : "8 أحرف على الأقل"}
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
              />
              <button
                type="button"
                aria-label={showPassword ? (isEn ? "Hide password" : "إخفاء كلمة المرور") : isEn ? "Show password" : "إظهار كلمة المرور"}
                onClick={() => setShowPassword((visible) => !visible)}
                className="min-h-12 rounded-xl border bg-surface-subtle/60 px-4 text-sm font-bold text-muted hover:text-ink"
              >
                {showPassword ? (isEn ? "Hide" : "إخفاء") : isEn ? "Show" : "إظهار"}
              </button>
            </div>
          </div>
          <div className="space-y-1.5">
            <label htmlFor="recovery-confirm-password" className="block text-sm font-bold">
              {isEn ? "Confirm new password" : "تأكيد كلمة المرور الجديدة"}
            </label>
            <input
              id="recovery-confirm-password"
              type={showPassword ? "text" : "password"}
              required
              minLength={8}
              autoComplete="new-password"
              className="min-h-12 w-full rounded-xl border bg-white px-4"
              value={confirmNewPassword}
              onChange={(event) => setConfirmNewPassword(event.target.value)}
            />
          </div>
          <button
            type="submit"
            disabled={busy || !supabase}
            className="min-h-12 w-full rounded-xl bg-brand px-5 text-base font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
          >
            {busy ? (isEn ? "Saving..." : "جاري الحفظ...") : isEn ? "Save new password" : "حفظ كلمة المرور الجديدة"}
          </button>
        </form>
        {feedback && <Banner tone={feedback.tone}>{feedback.text}</Banner>}
      </section>
    );
  }

  // Flow B: Signed-in account card with in-app password change
  if (session) {
    return (
      <section className="fw-card mx-auto w-full max-w-2xl space-y-5 p-6 sm:p-8">
        <div className="space-y-1">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-safe-soft px-3 py-1 text-xs font-bold text-safe">
            {isEn ? "Signed in" : "حساب متصل"}
          </span>
          <h2 className="text-xl font-extrabold">{isEn ? "Your Account" : "حسابك المسجّل"}</h2>
          <p className="text-sm text-muted">
            {isEn ? "You are connected to your household account." : "أنت متصل الآن بحساب أسرتك."}
          </p>
        </div>
        {authBanner && <Banner tone={authBanner.tone}>{authBanner.text}</Banner>}
        <p className="rounded-2xl bg-surface-subtle px-4 py-3 font-mono text-sm font-semibold" dir="ltr">
          {session.user.email}
        </p>

        <details className="rounded-2xl border bg-canvas/55 p-4">
          <summary className="cursor-pointer text-sm font-bold text-ink hover:text-brand">
            {isEn ? "Change password" : "تغيير كلمة المرور"}
          </summary>
          <form onSubmit={(event) => void handlePasswordUpdate(event, false)} className="mt-4 space-y-3">
            <div className="space-y-1.5">
              <label htmlFor="account-new-password" className="block text-xs font-bold">
                {isEn ? "New password" : "كلمة المرور الجديدة"}
              </label>
              <div className="flex gap-2">
                <input
                  id="account-new-password"
                  type={showPassword ? "text" : "password"}
                  required
                  minLength={8}
                  autoComplete="new-password"
                  className="min-h-11 min-w-0 flex-1 rounded-xl border bg-white px-3.5 text-sm"
                  placeholder={isEn ? "At least 8 characters" : "8 أحرف على الأقل"}
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((visible) => !visible)}
                  className="min-h-11 rounded-xl border bg-white px-3.5 text-xs font-bold text-muted hover:text-ink"
                >
                  {showPassword ? (isEn ? "Hide" : "إخفاء") : isEn ? "Show" : "إظهار"}
                </button>
              </div>
            </div>
            <div className="space-y-1.5">
              <label htmlFor="account-confirm-password" className="block text-xs font-bold">
                {isEn ? "Confirm new password" : "تأكيد كلمة المرور الجديدة"}
              </label>
              <input
                id="account-confirm-password"
                type={showPassword ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                className="min-h-11 w-full rounded-xl border bg-white px-3.5 text-sm"
                value={confirmNewPassword}
                onChange={(event) => setConfirmNewPassword(event.target.value)}
              />
            </div>
            <button
              type="submit"
              disabled={busy || !supabase}
              className="min-h-11 w-full rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {busy ? (isEn ? "Saving..." : "جاري الحفظ...") : isEn ? "Save new password" : "حفظ كلمة المرور الجديدة"}
            </button>
            {passwordChangeFeedback && <Banner tone={passwordChangeFeedback.tone}>{passwordChangeFeedback.text}</Banner>}
          </form>
        </details>

        <button
          type="button"
          className="min-h-11 rounded-xl border border-danger/40 bg-danger-soft/50 px-5 text-sm font-bold text-danger hover:bg-danger hover:text-white disabled:opacity-50"
          disabled={!supabase || busy}
          onClick={async () => {
            if (!supabase) return;
            setBusy(true);
            setFeedback(null);
            onClearAuthBanner();
            const { error } = await supabase.auth.signOut();
            setFeedback(error ? { tone: "danger", text: authErrorMessage(error.message) } : null);
            setBusy(false);
          }}
        >
          {busy ? (isEn ? "Signing out..." : "جاري تسجيل الخروج...") : isEn ? "Sign out" : "تسجيل الخروج"}
        </button>
        {feedback && <Banner tone={feedback.tone}>{feedback.text}</Banner>}
      </section>
    );
  }

  // Flow C: Unauthenticated sign-in / sign-up / forgot-password modes
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFeedback(null);
    setShowRepeatedSignupActions(false);
    setResendEmail(null);
    onClearAuthBanner();
    if (!supabase) {
      setFeedback({ tone: "danger", text: "إعداد تسجيل الدخول غير مكتمل. تواصل مع مسؤول النظام." });
      return;
    }

    const cleanEmail = email.trim();

    if (mode === "forgot") {
      setBusy(true);
      try {
        const { error } = await supabase.auth.resetPasswordForEmail(cleanEmail, {
          redirectTo: window.location.origin,
        });
        if (error) {
          setFeedback({ tone: "danger", text: authErrorMessage(error.message) });
        } else {
          setFeedback({
            tone: "ok",
            text: "إذا كان البريد مسجلًا لدينا، أرسلنا رابط إعادة تعيين كلمة المرور. افتح الرابط من بريدك (راجع أيضًا مجلد الرسائل غير المرغوب فيها).",
          });
        }
      } catch {
        setFeedback({ tone: "danger", text: "تعذر الاتصال بخدمة الحسابات. تحقق من اتصالك وحاول مرة أخرى." });
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "sign-up" && password !== confirmPassword) {
      setFeedback({ tone: "danger", text: "كلمتا المرور غير متطابقتين." });
      return;
    }

    setBusy(true);
    try {
      if (mode === "sign-in") {
        const result = await supabase.auth.signInWithPassword({ email: cleanEmail, password });
        if (result.error) {
          setFeedback({ tone: "danger", text: authErrorMessage(result.error.message) });
          if (result.error.message.toLowerCase().includes("email not confirmed")) {
            setResendEmail(cleanEmail);
          }
        }
      } else {
        const result = await supabase.auth.signUp({
          email: cleanEmail,
          password,
          options: { emailRedirectTo: window.location.origin },
        });
        if (result.error) {
          setFeedback({ tone: "danger", text: authErrorMessage(result.error.message) });
        } else if (
          result.data.user &&
          Array.isArray(result.data.user.identities) &&
          result.data.user.identities.length === 0
        ) {
          // Supabase returns error:null with empty identities[] on repeated signup of an existing email.
          setPassword("");
          setConfirmPassword("");
          setShowRepeatedSignupActions(true);
          setFeedback({
            tone: "warn",
            text: "هذا البريد مسجّل بالفعل. سجّل الدخول مباشرة أو استخدم «نسيت كلمة المرور؟» لإعادة تعيينها.",
          });
        } else {
          setPassword("");
          setConfirmPassword("");
          if (result.data.session) {
            setFeedback({ tone: "ok", text: "تم إنشاء الحساب وتسجيل الدخول." });
          } else {
            setResendEmail(cleanEmail);
            setFeedback({
              tone: "ok",
              text: "تم إرسال رسالة التأكيد إلى بريدك الإلكتروني. افتح الرابط لتفعيل الحساب.",
            });
          }
        }
      }
    } catch {
      setFeedback({ tone: "danger", text: "تعذر الاتصال بخدمة الحسابات. تحقق من اتصالك وحاول مرة أخرى." });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="fw-card mx-auto w-full max-w-xl space-y-6 p-6 sm:p-8">
      <div className="space-y-1.5">
        <h2 className="text-2xl font-extrabold">
          {mode === "forgot"
            ? isEn ? "Reset Password" : "إعادة تعيين كلمة المرور"
            : mode === "sign-up"
              ? isEn ? "Create Account" : "إنشاء حساب جديد"
              : isEn ? "Sign In" : "تسجيل الدخول"}
        </h2>
        <p className="text-sm text-muted">
          {mode === "forgot"
            ? isEn ? "Enter your email and we will send a password reset link." : "أدخل بريدك الإلكتروني وسنرسل لك رابطًا لتعيين كلمة مرور جديدة."
            : isEn ? "Save your household pantry and allergy rules." : "لحفظ مخزون أسرتك وقيود الحساسية."}
        </p>
      </div>
      {!supabase && <Banner tone="danger">{isEn ? "Authentication setup is incomplete." : "إعداد تسجيل الدخول غير مكتمل حاليًا."}</Banner>}
      {authBanner && <Banner tone={authBanner.tone}>{authBanner.text}</Banner>}

      {mode !== "forgot" && (
        <div className="grid grid-cols-2 gap-2 rounded-2xl bg-surface-subtle p-1.5">
          <button
            type="button"
            aria-pressed={mode === "sign-in"}
            onClick={() => switchMode("sign-in")}
            className={`min-h-11 rounded-xl px-4 text-sm font-bold ${mode === "sign-in" ? "bg-white text-brand shadow-sm" : "text-muted"}`}
          >
            {isEn ? "Sign in" : "تسجيل الدخول"}
          </button>
          <button
            type="button"
            aria-pressed={mode === "sign-up"}
            onClick={() => switchMode("sign-up")}
            className={`min-h-11 rounded-xl px-4 text-sm font-bold ${mode === "sign-up" ? "bg-white text-brand shadow-sm" : "text-muted"}`}
          >
            {isEn ? "Create account" : "حساب جديد"}
          </button>
        </div>
      )}

      <form onSubmit={submit} className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor="auth-email" className="block text-sm font-bold">{isEn ? "Email" : "البريد الإلكتروني"}</label>
          <input
            id="auth-email"
            type="email"
            required
            autoComplete="email"
            className="min-h-12 w-full rounded-xl border bg-white px-4"
            placeholder="name@example.com"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>

        {mode !== "forgot" && (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="auth-password" className="block text-sm font-bold">{isEn ? "Password" : "كلمة المرور"}</label>
              {mode === "sign-in" && (
                <button
                  type="button"
                  onClick={() => switchMode("forgot")}
                  className="text-xs font-bold text-brand hover:underline"
                >
                  {isEn ? "Forgot password?" : "نسيت كلمة المرور؟"}
                </button>
              )}
            </div>
            <div className="flex gap-2">
              <input
                id="auth-password"
                type={showPassword ? "text" : "password"}
                required
                minLength={mode === "sign-up" ? 8 : undefined}
                autoComplete={mode === "sign-in" ? "current-password" : "new-password"}
                className="min-h-12 min-w-0 flex-1 rounded-xl border bg-white px-4"
                placeholder={mode === "sign-up" ? (isEn ? "At least 8 characters" : "8 أحرف على الأقل") : isEn ? "Enter password" : "أدخل كلمة المرور"}
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              <button
                type="button"
                aria-label={showPassword ? (isEn ? "Hide password" : "إخفاء كلمة المرور") : isEn ? "Show password" : "إظهار كلمة المرور"}
                onClick={() => setShowPassword((visible) => !visible)}
                className="min-h-12 rounded-xl border bg-surface-subtle/60 px-4 text-sm font-bold text-muted hover:text-ink"
              >
                {showPassword ? (isEn ? "Hide" : "إخفاء") : isEn ? "Show" : "إظهار"}
              </button>
            </div>
          </div>
        )}

        {mode === "sign-up" && (
          <div className="space-y-1.5">
            <label htmlFor="auth-confirm-password" className="block text-sm font-bold">{isEn ? "Confirm password" : "تأكيد كلمة المرور"}</label>
            <input
              id="auth-confirm-password"
              type={showPassword ? "text" : "password"}
              required
              minLength={8}
              autoComplete="new-password"
              className="min-h-12 w-full rounded-xl border bg-white px-4"
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
            />
          </div>
        )}

        <button
          type="submit"
          disabled={busy || !supabase}
          className="min-h-12 w-full rounded-xl bg-brand px-5 text-base font-bold text-white shadow-sm hover:bg-brand-hover disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy
            ? isEn ? "Processing..." : "جاري المعالجة..."
            : mode === "forgot"
              ? isEn ? "Send reset link" : "إرسال رابط إعادة التعيين"
              : mode === "sign-in"
                ? isEn ? "Sign in" : "تسجيل الدخول"
                : isEn ? "Create account" : "إنشاء الحساب"}
        </button>

        {mode === "forgot" && (
          <button
            type="button"
            onClick={() => switchMode("sign-in")}
            className="min-h-10 w-full text-sm font-bold text-muted hover:text-brand"
          >
            {isEn ? "Back to sign in" : "العودة لتسجيل الدخول"}
          </button>
        )}
      </form>

      {feedback && <Banner tone={feedback.tone}>{feedback.text}</Banner>}

      {showRepeatedSignupActions && (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => switchMode("sign-in")}
            className="min-h-10 flex-1 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
          >
            {isEn ? "Sign in" : "تسجيل الدخول"}
          </button>
          <button
            type="button"
            onClick={() => switchMode("forgot")}
            className="min-h-10 flex-1 rounded-xl border border-brand px-4 text-xs font-bold text-brand hover:bg-brand-soft"
          >
            {isEn ? "Forgot password?" : "نسيت كلمة المرور؟"}
          </button>
        </div>
      )}

      {resendEmail && (
        <button
          type="button"
          disabled={resendBusy || !supabase}
          onClick={() => void handleResendConfirmation(resendEmail)}
          className="min-h-10 w-full rounded-xl border border-brand/40 bg-brand-soft/60 px-4 text-xs font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
        >
          {resendBusy
            ? isEn ? "Sending..." : "جاري الإرسال..."
            : isEn ? "Didn't receive email? Resend confirmation" : "لم تصلك الرسالة؟ إعادة إرسال رسالة التأكيد"}
        </button>
      )}
    </section>
  );
}

function AllergenSafetyPill({ hasVerifiedConstraints, lang = "ar" }: { hasVerifiedConstraints: boolean; lang?: Lang }) {
  const isEn = lang === "en";
  if (hasVerifiedConstraints) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-safe/25 bg-safe-soft px-2.5 py-0.5 text-xs font-bold text-safe">
        <ShieldCheckIcon className="h-3.5 w-3.5" />
        <span>{isEn ? "Allergy-safe" : "آمن لحساسيتك"}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex shrink-0 items-center rounded-full bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-muted">
      {isEn ? "Check ingredients" : "راجع المكونات"}
    </span>
  );
}

function formatCuisineLabel(cuisine: string | null): string | null {
  if (!cuisine) return null;
  const found = RECIPE_CUISINES.find((item) => item.value === cuisine.toLowerCase());
  return found ? found.label : cuisine;
}

const GUEST_REACTIONS_KEY = "foodwise_guest_reactions_v1";

interface LocalReactionState {
  savedIds: string[];
  dislikedIds: string[];
  cookedIds: string[];
  cookedThisWeek: number;
}

function loadGuestReactions(): LocalReactionState {
  try {
    const raw = window.localStorage.getItem(GUEST_REACTIONS_KEY);
    if (!raw) return { savedIds: [], dislikedIds: [], cookedIds: [], cookedThisWeek: 0 };
    const parsed = JSON.parse(raw) as Partial<LocalReactionState>;
    return {
      savedIds: Array.isArray(parsed.savedIds) ? parsed.savedIds : [],
      dislikedIds: Array.isArray(parsed.dislikedIds) ? parsed.dislikedIds : [],
      cookedIds: Array.isArray(parsed.cookedIds) ? parsed.cookedIds : [],
      cookedThisWeek: typeof parsed.cookedThisWeek === "number" ? parsed.cookedThisWeek : 0,
    };
  } catch {
    return { savedIds: [], dislikedIds: [], cookedIds: [], cookedThisWeek: 0 };
  }
}

function saveGuestReactions(state: LocalReactionState): void {
  try {
    window.localStorage.setItem(GUEST_REACTIONS_KEY, JSON.stringify(state));
  } catch {
    /* ignore quota errors */
  }
}

function MealScopeBar({
  lang = "ar",
  activeMembers,
  constraints,
  allergenLabels,
  targetScope,
  selectedMemberIds,
  onSelectWhole,
  onToggleMember,
  onOpenFamily,
}: {
  lang?: Lang;
  activeMembers: HouseholdMemberProfile[];
  constraints: DietaryConstraint[];
  allergenLabels: Record<AllergenCode, string>;
  targetScope: TargetScope;
  selectedMemberIds: string[];
  onSelectWhole: () => void;
  onToggleMember: (memberId: string) => void;
  onOpenFamily: () => void;
}) {
  const t = COPY[lang];
  if (activeMembers.length === 0) return null;

  const selectedSet = new Set(selectedMemberIds);
  const eatingMembers =
    targetScope === "whole_household"
      ? activeMembers
      : activeMembers.filter((m) => selectedSet.has(m.id));
  const eatingIds = new Set(eatingMembers.map((m) => m.id));
  const hasInfant = eatingMembers.some((m) => m.age_group === "infant");

  // Compute deterministic portion sum from exact server-provided multipliers
  const estimatedServings = eatingMembers
    .reduce((sum, m) => sum + Number(m.portion_multiplier || "1"), 0)
    .toFixed(1)
    .replace(/\.0$/, "");

  const effectiveAllergens = Array.from(
    new Set(
      constraints
        .filter((c): c is DietaryConstraint & { allergen_code: AllergenCode } => {
          if (c.constraint_type !== "allergen" || !c.allergen_code) return false;
          if (!c.member_profile_id && !c.member_user_id) return true;
          if (targetScope === "whole_household") {
            return !c.member_profile_id || activeMembers.some((m) => m.id === c.member_profile_id);
          }
          return Boolean(c.member_profile_id && eatingIds.has(c.member_profile_id));
        })
        .map((c) => allergenLabels[c.allergen_code]),
    ),
  );

  return (
    <div className="fw-card space-y-2.5 px-4 py-3.5 sm:px-5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-extrabold text-ink">{t.whoIsEating}</span>
        <div className="flex flex-wrap items-center gap-3 text-muted">
          <span>{t.estimatedServings} <strong className="text-ink">{estimatedServings}</strong></span>
          <button type="button" onClick={onOpenFamily} className="font-bold text-brand hover:underline">
            {t.manageFamily}
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onSelectWhole}
          className={`rounded-full border px-3.5 py-1.5 text-xs font-bold ${
            targetScope === "whole_household"
              ? "border-brand bg-brand text-white"
              : "bg-white text-ink hover:border-brand"
          }`}
        >
          الأسرة بالكامل
        </button>
        {activeMembers.map((member) => {
          const active = targetScope === "selected_members" && selectedSet.has(member.id);
          return (
            <button
              key={member.id}
              type="button"
              onClick={() => onToggleMember(member.id)}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-bold ${
                active
                  ? "border-brand bg-brand-soft text-brand"
                  : targetScope === "whole_household"
                    ? "bg-canvas text-ink hover:border-brand"
                    : "bg-white text-muted opacity-70 hover:opacity-100"
              }`}
            >
              <span
                className="h-2.5 w-2.5 rounded-full"
                style={{ backgroundColor: member.avatar_color }}
                aria-hidden="true"
              />
              <span>{member.display_name}</span>
            </button>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] font-medium text-muted">
        <span>
          الحماية المفعّلة:{" "}
          <strong className={effectiveAllergens.length > 0 ? "text-safe" : "text-ink"}>
            {effectiveAllergens.length > 0 ? effectiveAllergens.join("، ") : "لا توجد حساسيات لهذه الوجبة"}
          </strong>
        </span>
        {hasInfant && (
          <span className="font-bold text-brand">
            تنبيه للرضّع: تجنّب العسل تحت عمر سنة، وقلّل الملح والسكر.
          </span>
        )}
      </div>
    </div>
  );
}

function RecipeDetailModal({
  lang = "ar",
  recipe,
  hasVerifiedConstraints,
  isSaved,
  isCooked,
  onToggleSave,
  onMarkCooked,
  onToggleDislike,
  onAddShoppingNeeds,
  onOpenShoppingList,
  onClose,
}: {
  lang?: Lang;
  recipe: RecipeHit;
  hasVerifiedConstraints: boolean;
  isSaved: boolean;
  isCooked: boolean;
  onToggleSave: (recipeId: string) => void;
  onMarkCooked: (recipe: RecipeHit) => void;
  onToggleDislike: (recipe: RecipeHit) => void;
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
  onOpenShoppingList: () => void;
  onClose: () => void;
}) {
  const isEn = lang === "en";
  const [addedToast, setAddedToast] = useState<string | null>(null);
  const [cookCelebrated, setCookCelebrated] = useState(false);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const matchedSet = new Set(recipe.matched_pantry_slugs);
  const nearExpirySet = new Set(recipe.near_expiry_matched_slugs);
  const instructions = isEn
    ? recipe.instructions_en?.trim() || recipe.instructions_ar?.trim() || null
    : recipe.instructions_ar?.trim() || recipe.instructions_en?.trim() || null;
  const cuisineLabel = recipe.cuisine ? getCuisineLabel(recipe.cuisine, lang) : null;
  const youtubeUrl = `https://www.youtube.com/results?search_query=${encodeURIComponent(`${recipe.title_ar} ${recipe.title_en}`)}`;
  const missingLines = recipe.ingredients.filter((line) => !matchedSet.has(line.slug) && !line.is_optional);

  const addAllMissing = () => {
    const targets = missingLines.length > 0 ? missingLines : recipe.ingredients;
    onAddShoppingNeeds(
      targets.map((line) => ({
        name_ar: pickLocalized(lang, line.name_ar, line.name_en),
        quantity: line.quantity,
        unit_label: line.unit in UNIT_LABELS ? getUnitLabel(line.unit as CanonicalUnit, lang) : line.unit,
        note: isEn ? `For ${recipe.title_en || recipe.title_ar}` : `لوصفة ${recipe.title_ar}`,
        source: "recipe",
        ingredient_slug: line.slug,
      })),
    );
    setAddedToast(
      isEn
        ? `Added ${targets.length} ingredients to your shopping list.`
        : `تمت إضافة ${targets.length} مكوّن إلى قائمة مشترياتك.`,
    );
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="recipe-modal-title"
      className="fixed inset-0 z-50 flex items-end justify-center bg-ink/55 p-0 backdrop-blur-xs sm:items-center sm:p-6"
      onClick={onClose}
    >
      <div
        className="fw-modal-enter max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-t-3xl bg-white shadow-2xl sm:rounded-3xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="sticky top-0 z-10 flex items-center justify-between border-b bg-white/95 px-5 py-4 backdrop-blur sm:px-7">
          <div className="min-w-0">
            <h2 id="recipe-modal-title" className="truncate text-xl font-extrabold">
              {recipe.title_ar}
            </h2>
            {recipe.title_en && <p className="truncate text-xs text-muted">{recipe.title_en}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="إغلاق"
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border bg-surface-subtle/60 text-ink hover:bg-surface-subtle"
          >
            <CloseIcon className="h-4.5 w-4.5" />
          </button>
        </div>

        {recipe.image_url && (
          <img
            src={recipe.image_url}
            alt={recipe.title_ar}
            className="h-60 w-full object-cover sm:h-72"
            loading="lazy"
          />
        )}

        <div className="space-y-6 p-5 sm:p-8">
          <div className="flex flex-wrap items-center gap-2">
            <AllergenSafetyPill hasVerifiedConstraints={hasVerifiedConstraints} />
            {cuisineLabel && <span className="rounded-full bg-surface-subtle px-3 py-0.5 text-xs font-semibold">{cuisineLabel}</span>}
            <span className="rounded-full bg-surface-subtle px-3 py-0.5 text-xs font-semibold">{recipe.servings} حصص</span>
            {recipe.prep_time_min !== null && (
              <span className="rounded-full bg-surface-subtle px-3 py-0.5 text-xs font-semibold">تحضير {recipe.prep_time_min} د</span>
            )}
            {recipe.cook_time_min !== null && (
              <span className="rounded-full bg-surface-subtle px-3 py-0.5 text-xs font-semibold">طهي {recipe.cook_time_min} د</span>
            )}
            {recipe.matched_pantry_slugs.length > 0 && (
              <span className="rounded-full bg-safe-soft px-3 py-0.5 text-xs font-bold text-safe">
                بمخزونك: {recipe.matched_pantry_slugs.length}
              </span>
            )}
          </div>

          {recipe.has_unverified_units && (
            <Banner tone="warn">
              تحتوي هذه الوصفة على وحدات منزلية غير موثقة بالجرام بعد؛ لا يقوم النظام بتخمين أوزانها تلقائيًا.
            </Banner>
          )}

          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-lg font-extrabold">المكونات المطلوبة ({recipe.ingredients.length})</h3>
                {missingLines.length > 0 && (
                  <span className="text-xs text-muted">ينقصك {missingLines.length} مكوّن أساسي لتحضيرها</span>
                )}
              </div>
              <button
                type="button"
                onClick={addAllMissing}
                className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white shadow-sm hover:bg-brand-hover"
              >
                {missingLines.length > 0
                  ? `+ أضف النواقص لمشترياتي (${missingLines.length})`
                  : "+ أضف كل المكونات لمشترياتي"}
              </button>
            </div>
            {addedToast && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-safe/25 bg-safe-soft px-4 py-3 text-xs font-bold text-safe">
                <span>{addedToast}</span>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onOpenShoppingList();
                  }}
                  className="underline"
                >
                  افتح مشترياتي
                </button>
              </div>
            )}
            <ul className="divide-y rounded-2xl border bg-canvas/60">
              {recipe.ingredients.map((line) => {
                const isNearExpiry = nearExpirySet.has(line.slug);
                const isInPantry = matchedSet.has(line.slug);
                const unitLabel = line.unit in UNIT_LABELS ? UNIT_LABELS[line.unit as CanonicalUnit] : line.unit;
                return (
                  <li key={`${line.ingredient_id}-${line.unit}-${line.quantity}`} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5 text-sm">
                    <div className="min-w-0">
                      <span className="font-bold text-ink">{line.name_ar}</span>
                      <span className="mr-2 text-xs font-medium text-muted">
                        ({line.quantity} {unitLabel}{line.display_note ? ` · ${line.display_note}` : ""})
                      </span>
                      {line.measure_status === "unverified" && (
                        <span className="mt-0.5 block text-xs text-brand">وحدة منزلية غير موثقة للتحويل التلقائي</span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5">
                      {isNearExpiry ? (
                        <span className="rounded-full bg-safe-soft px-3 py-1 text-xs font-bold text-safe">
                          قريب الانتهاء بمخزونك
                        </span>
                      ) : isInPantry ? (
                        <span className="rounded-full bg-safe-soft px-3 py-1 text-xs font-bold text-safe">
                          متوفر بمخزونك
                        </span>
                      ) : line.is_optional ? (
                        <span className="rounded-full bg-white px-3 py-1 text-xs text-muted">اختياري</span>
                      ) : (
                        <button
                          type="button"
                          onClick={() => {
                            onAddShoppingNeeds([
                              {
                                name_ar: line.name_ar,
                                quantity: line.quantity,
                                unit_label: unitLabel,
                                note: `لوصفة ${recipe.title_ar}`,
                                source: "recipe",
                                ingredient_slug: line.slug,
                              },
                            ]);
                            setAddedToast(`أُضيف «${line.name_ar}» إلى مشترياتك.`);
                          }}
                          className="rounded-full bg-brand-soft px-3 py-1 text-xs font-bold text-brand hover:bg-brand hover:text-white"
                        >
                          + أضف لمشترياتي
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>

          <section className="space-y-3">
            <h3 className="text-lg font-extrabold">خطوات التحضير</h3>
            {instructions ? (
              <div
                dir={recipe.instructions_ar ? "rtl" : "ltr"}
                className="rounded-2xl border bg-canvas/80 p-5 text-base leading-8 whitespace-pre-line"
              >
                {instructions}
              </div>
            ) : (
              <p className="text-sm text-muted">لا تتوفر خطوات نصية مفصلة في المصدر؛ يمكنك فتح فيديو التحضير أو المصدر الأصلي أدناه.</p>
            )}
          </section>

          <div className="flex flex-wrap items-center gap-2 border-t pt-5">
            <button
              type="button"
              onClick={() => onToggleSave(recipe.recipe_id)}
              className={`inline-flex min-h-11 items-center gap-2 rounded-xl border px-4 text-xs font-bold ${
                isSaved
                  ? "fw-pop border-danger/35 bg-danger-soft text-danger"
                  : "bg-white text-ink hover:border-danger/35 hover:text-danger"
              }`}
            >
              <HeartIcon className="h-4 w-4" filled={isSaved} />
              <span>{isSaved ? "في المفضلة" : "حفظ في المفضلة"}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                onMarkCooked(recipe);
                setCookCelebrated(true);
                window.setTimeout(() => setCookCelebrated(false), 1200);
              }}
              className={`inline-flex min-h-11 items-center gap-2 rounded-xl px-4 text-xs font-bold ${
                cookCelebrated
                  ? "fw-celebrate bg-safe text-white"
                  : isCooked
                    ? "border border-safe/35 bg-safe-soft text-safe"
                    : "bg-safe text-white hover:opacity-95"
              }`}
            >
              <CheckCircleIcon className="h-4 w-4" />
              <span>{cookCelebrated ? "بالهنا والشفا!" : isCooked ? "تم طبخها سابقًا" : "طبخناها اليوم"}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                onToggleDislike(recipe);
                onClose();
              }}
              className="inline-flex min-h-11 items-center gap-1.5 rounded-xl border bg-white px-3.5 text-xs font-semibold text-muted hover:border-danger/40 hover:text-danger"
            >
              <ThumbsDownIcon className="h-4 w-4" />
              <span>غير مناسبة لنا</span>
            </button>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row">
            <a
              href={youtubeUrl}
              target="_blank"
              rel="noreferrer"
              className="flex min-h-12 flex-1 items-center justify-center rounded-xl bg-danger px-5 text-sm font-bold text-white shadow-sm hover:opacity-95"
            >
              فيديو التحضير على يوتيوب
            </a>
            <a
              href={recipe.citation.source_url}
              target="_blank"
              rel="noreferrer"
              className="flex min-h-12 flex-1 items-center justify-center rounded-xl border border-brand px-5 text-sm font-bold text-brand hover:bg-brand-soft"
            >
              المصدر الموثق للوصفة
            </a>
          </div>
        </div>
      </div>
    </div>
  );
}

const COPILOT_STARTER_PROMPTS = [
  {
    label: "اطبخ بالموجود عندي",
    prompt: "اقترح أكلة سريعة بالمكونات الموجودة في مخزوني",
  },
  {
    label: "استهلك قريب الانتهاء",
    prompt: "وصفة تستهلك المكونات قريبة الانتهاء أولًا",
  },
  {
    label: "غداء اقتصادي",
    prompt: "غداء مصري اقتصادي ومغذي للأسرة",
  },
  {
    label: "عشاء عالي البروتين",
    prompt: "عشاء خفيف غني بالبروتين وسهل التحضير",
  },
];

const COMPARISON_METRICS: { value: ComparisonMetric; label: string }[] = [
  { value: "protein_100g", label: "البروتين لكل 100 جم" },
  { value: "calories_100g", label: "السعرات لكل 100 جم" },
  { value: "fiber_100g", label: "الألياف لكل 100 جم" },
  { value: "sugar_100g", label: "السكر لكل 100 جم" },
  { value: "protein_per_100_kcal", label: "البروتين لكل 100 سعرة" },
];

interface CopilotConversationTurn {
  id: string;
  userPrompt: string;
  answer?: CopilotAnswer;
  localShoppingReply?: string;
}

function CopilotPanel({
  lang,
  token,
  householdId,
  firstName,
  hasVerifiedConstraints,
  targetScope,
  targetMemberIds,
  savedRecipeIds,
  cookedRecipeIds,
  onToggleSave,
  onMarkCooked,
  onToggleDislike,
  onAddShoppingNeeds,
  onOpenShoppingList,
  onOpenAccount,
  scopeBar,
}: {
  lang: Lang;
  token: string | null;
  householdId: string | null;
  firstName: string | null;
  hasVerifiedConstraints: boolean;
  targetScope: TargetScope;
  targetMemberIds: string[];
  savedRecipeIds: Set<string>;
  cookedRecipeIds: Set<string>;
  onToggleSave: (recipeId: string) => void;
  onMarkCooked: (recipe: RecipeHit) => void;
  onToggleDislike: (recipe: RecipeHit) => void;
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
  onOpenShoppingList: () => void;
  onOpenAccount: () => void;
  scopeBar?: React.ReactNode;
}) {
  const t = COPY[lang];
  const [q, setQ] = useState("");
  const [turns, setTurns] = useState<CopilotConversationTurn[]>([]);
  const [busy, setBusy] = useState(false);
  const [detailBusySlug, setDetailBusySlug] = useState<string | null>(null);
  const [selectedRecipe, setSelectedRecipe] = useState<RecipeHit | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [compareItems, setCompareItems] = useState<Ingredient[]>([]);
  const [slugA, setSlugA] = useState("");
  const [slugB, setSlugB] = useState("");
  const [metric, setMetric] = useState<ComparisonMetric>("protein_100g");
  const [prepState, setPrepState] = useState<PreparationState>("raw");
  const threadEndRef = useRef<HTMLDivElement | null>(null);

  const runPrompt = async (
    promptText: string,
    compare?: { slugs: string[]; metric: ComparisonMetric; state: PreparationState },
  ) => {
    const cleaned = promptText.trim();
    if (!cleaned) return;
    setErr(null);

    const turnId = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;

    // Direct conversational bridge to Shopping List when user asks Copilot to add groceries
    if (!compare && isExplicitShoppingCommandForCopilot(cleaned)) {
      const parsed = parseShoppingConversationTurn(cleaned);
      if (parsed && parsed.kind === "add_items") {
        onAddShoppingNeeds(parsed.items);
        const summary = parsed.items
          .map((item) => `${item.name_ar} (${item.quantity ?? "1"} ${item.unit_label ?? "عبوة"})`)
          .join("، ");
        const reply = `تمت إضافة الأصناف إلى قائمة مشترياتك: ${summary}.`;
        setTurns((prev) => [...prev, { id: turnId, userPrompt: cleaned, localShoppingReply: reply }]);
        setQ("");
        window.setTimeout(() => threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 80);
        return;
      }
    }

    setBusy(true);
    try {
      const scopeExtras =
        householdId && targetScope === "selected_members" && targetMemberIds.length > 0
          ? { target_scope: targetScope, target_member_ids: targetMemberIds }
          : {};
      const answer = await api.copilot(
        cleaned,
        householdId,
        token,
        compare || Object.keys(scopeExtras).length > 0
          ? {
              ...(compare
                ? {
                    compare_ingredient_slugs: compare.slugs,
                    compare_metric: compare.metric,
                    compare_state: compare.state,
                  }
                : {}),
              ...scopeExtras,
            }
          : undefined,
      );
      setTurns((prev) => [...prev, { id: turnId, userPrompt: cleaned, answer }]);
      setQ("");
      window.setTimeout(() => threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 80);
    } catch (x) {
      if (x instanceof ApiError && x.status === 429) {
        setErr("طلبات كثيرة، حاول بعد قليل");
      } else if (x instanceof ApiError && x.status === 401) {
        setErr("انتهت صلاحية جلستك. سجّل الدخول مرة أخرى.");
      } else {
        setErr((x as Error).message);
      }
    } finally {
      setBusy(false);
    }
  };

  const voice = useArabicVoiceInput((transcript) => {
    setQ(transcript);
    void runPrompt(transcript);
  }, token);

  const ask = async (e: FormEvent) => {
    e.preventDefault();
    await runPrompt(q);
  };

  const loadComparisonCatalog = () => {
    if (compareItems.length > 0) return;
    api
      .ingredients("", 80)
      .then((list) => {
        setCompareItems(list);
        if (list[0]) setSlugA(list[0].slug);
        if (list[1]) setSlugB(list[1].slug);
      })
      .catch(() => undefined);
  };

  const runComparison = async (event: FormEvent) => {
    event.preventDefault();
    if (!slugA || !slugB || slugA === slugB) {
      setErr("اختر مكونين مختلفين لإجراء المقارنة لكل 100 جم.");
      return;
    }
    const label = COMPARISON_METRICS.find((m) => m.value === metric)?.label ?? metric;
    await runPrompt(`قارن بين المكونين من حيث ${label}`, {
      slugs: [slugA, slugB],
      metric,
      state: prepState,
    });
  };

  const openRecommendationDetail = async (slug: string, titleEn: string, titleAr: string) => {
    setDetailBusySlug(slug);
    setErr(null);
    try {
      const searchRes = await api.searchRecipes(titleEn || titleAr, householdId, token, { topK: 10 });
      const exact = searchRes.recipes.find((item) => item.slug === slug) ?? searchRes.recipes[0] ?? null;
      if (exact) {
        setSelectedRecipe(exact);
      } else {
        setErr("تعذر تحميل تفاصيل الوصفة الكاملة حاليًا.");
      }
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setDetailBusySlug(null);
    }
  };

  // Strict login gate: Assistant is ONLY available to authenticated users
  if (!token) {
    return (
      <div className="fw-enter mx-auto w-full max-w-xl">
        <section className="fw-card space-y-5 p-8 text-center sm:p-10">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-soft text-brand">
            <LockIcon className="h-7 w-7" />
          </div>
          <div className="space-y-2">
            <h2 className="text-2xl font-extrabold text-ink">{t.copilotLockTitle}</h2>
            <p className="mx-auto max-w-md text-sm leading-relaxed text-muted">{t.copilotLockDesc}</p>
          </div>
          <button
            type="button"
            onClick={onOpenAccount}
            className="min-h-12 rounded-2xl bg-brand px-7 text-sm font-bold text-white shadow-sm hover:bg-brand-hover"
          >
            {t.copilotLockCta}
          </button>
        </section>
      </div>
    );
  }

  return (
    <div className="fw-enter mx-auto w-full max-w-4xl space-y-6">
      {scopeBar}
      <section className="fw-card space-y-5 p-5 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <h2 className="text-2xl font-extrabold text-ink">
              {lang === "en" ? `Hello${firstName ? ` ${firstName}` : ""}` : `${arabicTimeGreeting()}${firstName ? ` ${firstName}` : ""}`}
            </h2>
            <p className="text-sm text-muted">
              {t.copilotSubtitle}
            </p>
          </div>
          {turns.length > 0 && (
            <button
              type="button"
              onClick={() => setTurns([])}
              className="rounded-xl border px-3 py-1.5 text-xs font-bold text-muted hover:text-danger"
            >
              مسح المحادثة
            </button>
          )}
        </div>

        {/* Unified prompt bar with inline mic icon */}
        <form
          onSubmit={ask}
          className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5"
        >
          <input
            className="fw-bare-input min-h-11 min-w-0 flex-1 px-3 text-sm text-ink placeholder:text-muted/80 sm:text-base"
            placeholder="اسأل عن أكلة، أو أضف لمشترياتك..."
            value={(voice.listening || voice.transcribing) && voice.interimText ? voice.interimText : q}
            readOnly={voice.listening || voice.transcribing}
            onChange={(e) => setQ(e.target.value)}
          />
          <InlineVoiceMicButton
            listening={voice.listening}
            transcribing={voice.transcribing}
            disabled={busy}
            onClick={voice.toggleListening}
          />
          <button
            type="submit"
            disabled={busy || voice.listening || voice.transcribing || !q.trim()}
            className="min-h-11 shrink-0 rounded-xl bg-brand px-5 text-sm font-bold text-white shadow-xs hover:bg-brand-hover disabled:opacity-40"
          >
            {busy ? "جاري البحث..." : "إرسال"}
          </button>
        </form>

        {voice.voiceError && <Banner tone="danger">{voice.voiceError}</Banner>}

        <div className="flex flex-wrap gap-2">
          {COPILOT_STARTER_PROMPTS.map((item) => (
            <button
              key={item.label}
              type="button"
              disabled={busy}
              onClick={() => void runPrompt(item.prompt)}
              className="rounded-full border border-brand/20 bg-brand-soft/65 px-4 py-2 text-xs font-semibold text-ink hover:border-brand hover:bg-brand hover:text-white disabled:opacity-50"
            >
              {item.label}
            </button>
          ))}
        </div>

        <details
          onToggle={(e) => {
            if ((e.currentTarget as HTMLDetailsElement).open) loadComparisonCatalog();
          }}
          className="rounded-2xl border bg-canvas/50 px-4 py-3"
        >
          <summary className="cursor-pointer text-xs font-bold text-muted hover:text-ink">
            مقارنة القيم الغذائية لكل 100 جم
          </summary>
          <form onSubmit={runComparison} className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-4">
            <select aria-label="المكون الأول" className="min-h-11 rounded-xl border bg-white px-3 text-sm" value={slugA} onChange={(e) => setSlugA(e.target.value)}>
              {compareItems.map((item) => <option key={item.id} value={item.slug}>{item.name_ar}</option>)}
            </select>
            <select aria-label="المكون الثاني" className="min-h-11 rounded-xl border bg-white px-3 text-sm" value={slugB} onChange={(e) => setSlugB(e.target.value)}>
              {compareItems.map((item) => <option key={item.id} value={item.slug}>{item.name_ar}</option>)}
            </select>
            <select aria-label="معيار المقارنة" className="min-h-11 rounded-xl border bg-white px-3 text-sm" value={metric} onChange={(e) => setMetric(e.target.value as ComparisonMetric)}>
              {COMPARISON_METRICS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </select>
            <div className="flex gap-2">
              <select aria-label="حالة التحضير" className="min-h-11 flex-1 rounded-xl border bg-white px-3 text-sm" value={prepState} onChange={(e) => setPrepState(e.target.value as PreparationState)}>
                <option value="raw">خام</option>
                <option value="cooked">مطبوخ</option>
              </select>
              <button type="submit" disabled={busy || compareItems.length < 2} className="min-h-11 rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-50">
                قارن
              </button>
            </div>
          </form>
        </details>
      </section>

      {err && <Banner tone="danger">{err}</Banner>}

      {turns.map((turn) => {
        const ans = turn.answer;
        return (
          <div key={turn.id} className="fw-enter space-y-4">
            <div className="flex justify-start">
              <div className="max-w-[85%] rounded-2xl rounded-tr-sm bg-ink px-4 py-3 text-sm font-semibold text-white sm:text-base">
                {turn.userPrompt}
              </div>
            </div>

            {turn.localShoppingReply && (
              <div className="fw-card flex flex-wrap items-center justify-between gap-3 border-safe/30 bg-safe-soft/75 p-4 sm:p-5">
                <p className="text-sm font-bold text-safe">{turn.localShoppingReply}</p>
                <button
                  type="button"
                  onClick={onOpenShoppingList}
                  className="min-h-9 rounded-xl bg-safe px-4 text-xs font-bold text-white"
                >
                  افتح مشترياتي
                </button>
              </div>
            )}

            {ans && (
              <div className="space-y-4">
                <div className="fw-card p-5 sm:p-6">
                  <div className="text-sm leading-8 whitespace-pre-line sm:text-base">{ans.answer_ar}</div>
                </div>

                {ans.comparison && (
                  <section className="fw-card space-y-4 border-brand/25 p-5 sm:p-6">
                    <h3 className="text-base font-extrabold text-ink">مقارنة لكل 100 جم</h3>
                    <p className="text-sm text-muted">{ans.comparison.summary_ar}</p>
                    {ans.comparison.state_mismatch_warning_ar && (
                      <Banner tone="warn">{ans.comparison.state_mismatch_warning_ar}</Banner>
                    )}
                    {ans.comparison.ranked_items.length > 0 && (
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        {ans.comparison.ranked_items.map((item, idx) => (
                          <div
                            key={`${item.item_id}-${item.state}`}
                            className={`rounded-2xl border p-4 text-sm ${idx === 0 ? "border-safe/35 bg-safe-soft/65" : "bg-canvas"}`}
                          >
                            <div className="flex items-center justify-between font-extrabold">
                              <span>{item.name_ar}</span>
                              <span className="rounded-full bg-white px-2.5 py-0.5 text-xs text-muted">
                                {item.state === "cooked" ? "مطبوخ" : "خام"}
                              </span>
                            </div>
                            <p className="mt-2 text-xs leading-relaxed text-muted">
                              بروتين: <strong className="text-ink">{item.protein_100g ?? "—"} جم</strong> · سعرات:{" "}
                              <strong className="text-ink">{item.calories_100g ?? "—"}</strong> · ألياف:{" "}
                              <strong className="text-ink">{item.fiber_100g ?? "—"} جم</strong> · سكر:{" "}
                              <strong className="text-ink">{item.sugar_100g ?? "—"} جم</strong>
                            </p>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}

                {ans.safety_notices_ar.length > 0 && (
                  <Banner tone="danger">
                    <div className="mb-1 flex items-center gap-1.5 font-bold">
                      <ShieldCheckIcon className="h-4 w-4" />
                      <span>تنبيه حساسية</span>
                    </div>
                    <ul className="list-disc space-y-1 pr-5">{ans.safety_notices_ar.map((n) => <li key={n}>{n}</li>)}</ul>
                  </Banner>
                )}

                <div className="space-y-3">
                  {ans.recommendations.map((r) => (
                    <article key={r.slug} className="fw-card-interactive space-y-3 p-5 sm:p-6">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <h3 className="text-lg font-extrabold">{r.title_ar}</h3>
                        <AllergenSafetyPill hasVerifiedConstraints={hasVerifiedConstraints} />
                      </div>
                      <p className="text-sm leading-relaxed text-muted">{r.reason_ar}</p>
                      {r.missing_ingredient_slugs.length > 0 && (
                        <p className="text-xs font-medium text-muted">ينقصك {r.missing_ingredient_slugs.length} مكونات أساسية</p>
                      )}
                      <div className="flex flex-wrap items-center gap-3 pt-1 text-sm">
                        <button
                          type="button"
                          disabled={detailBusySlug === r.slug}
                          onClick={() => void openRecommendationDetail(r.slug, r.title_en, r.title_ar)}
                          className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                        >
                          {detailBusySlug === r.slug ? "جاري الفتح..." : "عرض المكونات والخطوات"}
                        </button>
                        <a
                          className="inline-flex min-h-10 items-center rounded-xl border bg-surface px-3.5 text-xs font-bold text-ink hover:bg-surface-subtle"
                          href={`https://www.youtube.com/results?search_query=${encodeURIComponent(r.title_ar + " " + r.title_en)}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          فيديو التحضير
                        </a>
                        <a className="text-xs font-semibold text-brand hover:underline" href={r.source_url} target="_blank" rel="noreferrer">
                          المصدر
                        </a>
                      </div>
                    </article>
                  ))}
                </div>
              </div>
            )}
          </div>
        );
      })}

      {busy && (
        <div className="fw-card space-y-4 p-6">
          <div className="fw-skeleton h-5 w-1/3 rounded-lg" />
          <div className="fw-skeleton h-4 w-full rounded-lg" />
          <div className="fw-skeleton h-4 w-5/6 rounded-lg" />
          <div className="grid grid-cols-1 gap-3 pt-2 sm:grid-cols-2">
            <div className="fw-skeleton h-28 rounded-2xl" />
            <div className="fw-skeleton h-28 rounded-2xl" />
          </div>
        </div>
      )}

      <div ref={threadEndRef} />
      {selectedRecipe && (
        <RecipeDetailModal
          lang={lang}
          recipe={selectedRecipe}
          hasVerifiedConstraints={hasVerifiedConstraints}
          isSaved={savedRecipeIds.has(selectedRecipe.recipe_id)}
          isCooked={cookedRecipeIds.has(selectedRecipe.recipe_id)}
          onToggleSave={onToggleSave}
          onMarkCooked={onMarkCooked}
          onToggleDislike={onToggleDislike}
          onAddShoppingNeeds={onAddShoppingNeeds}
          onOpenShoppingList={onOpenShoppingList}
          onClose={() => setSelectedRecipe(null)}
        />
      )}
    </div>
  );
}

function SearchPanel({
  lang,
  token,
  householdId,
  hasVerifiedConstraints,
  targetScope,
  targetMemberIds,
  savedRecipeIds,
  dislikedRecipeIds,
  cookedRecipeIds,
  cookedThisWeek,
  onToggleSave,
  onMarkCooked,
  onToggleDislike,
  onUndoDislike,
  initialQuery,
  onConsumeInitialQuery,
  onAddShoppingNeeds,
  onOpenShoppingList,
  scopeBar,
}: {
  lang: Lang;
  token: string | null;
  householdId: string | null;
  hasVerifiedConstraints: boolean;
  targetScope: TargetScope;
  targetMemberIds: string[];
  savedRecipeIds: Set<string>;
  dislikedRecipeIds: Set<string>;
  cookedRecipeIds: Set<string>;
  cookedThisWeek: number;
  onToggleSave: (recipeId: string) => void;
  onMarkCooked: (recipe: RecipeHit) => void;
  onToggleDislike: (recipe: RecipeHit) => void;
  onUndoDislike: (recipeId: string) => void;
  initialQuery: string | null;
  onConsumeInitialQuery: () => void;
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
  onOpenShoppingList: () => void;
  scopeBar?: React.ReactNode;
}) {
  const t = COPY[lang];
  const [q, setQ] = useState(initialQuery ?? "");
  const [cuisine, setCuisine] = useState("");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [lastHiddenRecipe, setLastHiddenRecipe] = useState<{ id: string; title: string } | null>(null);
  const [popId, setPopId] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [res, setRes] = useState<RecipeSearchResult | null>(null);
  const [selectedRecipe, setSelectedRecipe] = useState<RecipeHit | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const requestSequence = useRef(0);
  const pageSize = 12;
  const scopeKey = targetScope === "selected_members" ? targetMemberIds.slice().sort().join(",") : "whole";
  const loadRecipes = async (queryText: string, selectedCuisine = cuisine) => {
    const sequence = ++requestSequence.current;
    setBusy(true);
    setErr(null);
    setPage(1);
    try {
      const result = await api.searchRecipes(queryText, householdId, token, {
        cuisine: selectedCuisine || null,
        topK: 160,
        ...(householdId && targetScope === "selected_members" && targetMemberIds.length > 0
          ? { targetScope, targetMemberIds }
          : {}),
      });
      if (sequence === requestSequence.current) setRes(result);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401 && token) {
        try {
          const guestResult = await api.searchRecipes(queryText, null, null, {
            cuisine: selectedCuisine || null,
            topK: 160,
          });
          if (sequence === requestSequence.current) setRes(guestResult);
          return;
        } catch {
          if (sequence === requestSequence.current) {
            setErr("انتهت صلاحية جلستك. سجّل الدخول مرة أخرى.");
          }
          return;
        }
      }
      if (sequence === requestSequence.current) setErr((error as Error).message);
    } finally {
      if (sequence === requestSequence.current) setBusy(false);
    }
  };
  useEffect(() => {
    const seedQuery = initialQuery ?? "";
    if (initialQuery !== null) {
      setQ(initialQuery);
      onConsumeInitialQuery();
    }
    void loadRecipes(seedQuery, cuisine);
    return () => { requestSequence.current += 1; };
  }, [householdId, token, initialQuery, scopeKey]);

  const go = async (e: FormEvent) => {
    e.preventDefault();
    await loadRecipes(q.trim());
  };
  const recipeVoice = useArabicVoiceInput((transcript) => {
    setQ(transcript);
    void loadRecipes(transcript.trim());
  }, token);
  const rawRecipes = res?.recipes ?? [];
  const recipes = rawRecipes.filter((r) => {
    if (dislikedRecipeIds.has(r.recipe_id)) return false;
    if (favoritesOnly && !savedRecipeIds.has(r.recipe_id)) return false;
    return true;
  });
  const pageCount = Math.ceil(recipes.length / pageSize);
  const visibleRecipes = recipes.slice((page - 1) * pageSize, page * pageSize);

  const triggerSave = (recipeId: string) => {
    onToggleSave(recipeId);
    setPopId(recipeId);
    window.setTimeout(() => setPopId((cur) => (cur === recipeId ? null : cur)), 380);
  };

  const triggerDislike = (recipe: RecipeHit) => {
    onToggleDislike(recipe);
    setLastHiddenRecipe({ id: recipe.recipe_id, title: recipe.title_ar });
  };

  return (
    <div className="fw-enter mx-auto w-full max-w-6xl space-y-5">
      {scopeBar}
      <section className="fw-card space-y-5 p-5 sm:p-7">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <h2 className="text-2xl font-extrabold text-ink">
              {t.recipesTitle}
              {recipes.length > 0 && (
                <span className="mx-2 rounded-full bg-brand-soft px-2.5 py-0.5 text-sm font-extrabold text-brand">
                  {recipes.length}
                </span>
              )}
            </h2>
            <p className="text-sm text-muted">{t.recipesSubtitle}</p>
          </div>
          {cookedThisWeek > 0 && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-safe/25 bg-safe-soft px-3.5 py-1.5 text-xs font-bold text-safe">
              <ChefHatIcon className="h-4 w-4" />
              <span>
                {lang === "en"
                  ? `Cooked ${cookedThisWeek} ${cookedThisWeek === 1 ? "meal" : "meals"} this week`
                  : `طبختم ${cookedThisWeek} ${cookedThisWeek === 1 ? "وصفة" : "وصفات"} هذا الأسبوع`}
              </span>
            </span>
          )}
        </div>

        {/* Unified recipe search bar with inline mic icon */}
        <form
          onSubmit={go}
          className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5"
        >
          <span className="flex h-10 w-9 shrink-0 items-center justify-center text-brand/80" aria-hidden="true">
            <SearchIcon className="h-4.5 w-4.5" />
          </span>
          <input
            className="fw-bare-input min-h-10 min-w-0 flex-1 px-1 text-sm text-ink placeholder:text-muted/80 sm:text-base"
            placeholder={t.recipesPlaceholder}
            value={(recipeVoice.listening || recipeVoice.transcribing) && recipeVoice.interimText ? recipeVoice.interimText : q}
            readOnly={recipeVoice.listening || recipeVoice.transcribing}
            onChange={(e) => setQ(e.target.value)}
          />
          <InlineVoiceMicButton
            listening={recipeVoice.listening}
            transcribing={recipeVoice.transcribing}
            disabled={busy}
            onClick={recipeVoice.toggleListening}
          />
          <button
            disabled={busy || recipeVoice.listening || recipeVoice.transcribing}
            className="min-h-10 shrink-0 rounded-xl bg-brand px-5 text-sm font-bold text-white shadow-xs hover:bg-brand-hover disabled:opacity-40"
          >
            {busy ? t.searching : t.search}
          </button>
        </form>

        {recipeVoice.voiceError && <Banner tone="danger">{recipeVoice.voiceError}</Banner>}

        <div className="flex items-center gap-2 overflow-x-auto pb-1 whitespace-nowrap">
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setFavoritesOnly(false);
              setCuisine("");
              setPage(1);
              void loadRecipes(q.trim(), "");
            }}
            className={`rounded-full border px-4 py-1.5 text-xs font-bold ${
              cuisine === "" && !favoritesOnly ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
            }`}
          >
            {t.all}
          </button>
          <button
            type="button"
            onClick={() => {
              setFavoritesOnly((cur) => !cur);
              setPage(1);
            }}
            className={`inline-flex items-center gap-1 rounded-full border px-4 py-1.5 text-xs font-bold ${
              favoritesOnly ? "border-danger bg-danger text-white" : "bg-white text-ink hover:border-danger hover:text-danger"
            }`}
          >
            <HeartIcon className="h-3.5 w-3.5" filled={favoritesOnly} />
            <span>{t.favorites} ({savedRecipeIds.size})</span>
          </button>
          {RECIPE_CUISINES.map((option) => {
            const active = cuisine === option.value;
            return (
              <button
                key={option.value}
                type="button"
                disabled={busy}
                onClick={() => {
                  setCuisine(option.value);
                  void loadRecipes(q.trim(), option.value);
                }}
                className={`rounded-full border px-4 py-1.5 text-xs font-bold ${
                  active ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                }`}
              >
                {getCuisineLabel(option.value, lang)}
              </button>
            );
          })}
        </div>
      </section>

      {err && <Banner tone="danger">{err}</Banner>}
      {lastHiddenRecipe && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border bg-surface-subtle px-4 py-2.5 text-xs font-semibold">
          <span>تم إخفاء «{lastHiddenRecipe.title}» من اقتراحاتكم.</span>
          <button
            type="button"
            onClick={() => {
              onUndoDislike(lastHiddenRecipe.id);
              setLastHiddenRecipe(null);
            }}
            className="font-bold text-brand hover:underline"
          >
            تراجع
          </button>
        </div>
      )}
      {res && res.safety_notices_ar.length > 0 && <Banner tone="danger">{res.safety_notices_ar.join(" · ")}</Banner>}

      {busy && (
        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3" aria-label="جاري تحميل الوصفات">
          {Array.from({ length: 6 }, (_, idx) => (
            <div key={idx} className="fw-card overflow-hidden">
              <div className="fw-skeleton h-52 w-full" />
              <div className="space-y-3 p-5">
                <div className="fw-skeleton h-5 w-3/4 rounded-lg" />
                <div className="fw-skeleton h-4 w-1/2 rounded-lg" />
                <div className="fw-skeleton h-3 w-full rounded-lg" />
              </div>
            </div>
          ))}
        </div>
      )}

      {!busy && !err && res && recipes.length === 0 && (
        <Banner tone="warn">لا توجد وصفات مطابقة حاليًا. جرّب اسم مكوّن آخر أو اختر «كل المطابخ».</Banner>
      )}

      {!busy && recipes.length > 0 && (
        <>
          <div className="flex items-center justify-between px-1 text-sm text-muted" aria-live="polite">
            <span>عدد الوصفات المطابقة: <strong className="text-ink">{recipes.length}</strong></span>
            <span>صفحة {page} من {pageCount}</span>
          </div>

          <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {visibleRecipes.map((r) => {
              const verifiedSafe = hasVerifiedConstraints || (res?.active_allergens.length ?? 0) > 0;
              const cuisineLabel = formatCuisineLabel(r.cuisine);
              const coveragePct = Math.min(100, Math.round(Number(r.pantry_coverage_ratio || "0") * 100));
              const isSaved = savedRecipeIds.has(r.recipe_id);
              const isCooked = cookedRecipeIds.has(r.recipe_id);
              return (
                <article
                  key={r.slug}
                  className="fw-card-interactive group flex flex-col overflow-hidden text-right"
                >
                  <div className="relative h-52 w-full overflow-hidden bg-surface-subtle">
                    <button
                      type="button"
                      onClick={() => setSelectedRecipe(r)}
                      className="block h-full w-full"
                    >
                      {r.image_url ? (
                        <img
                          src={r.image_url}
                          alt={r.title_ar}
                          className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                          loading="lazy"
                          decoding="async"
                        />
                      ) : (
                        <div className="flex h-full items-center justify-center text-muted">
                          <BookOpenIcon className="h-8 w-8 opacity-40" />
                        </div>
                      )}
                    </button>
                    {cuisineLabel && (
                      <span className="pointer-events-none absolute top-3 right-3 rounded-full bg-white/92 px-3 py-1 text-xs font-bold text-ink shadow-xs backdrop-blur-xs">
                        {cuisineLabel}
                      </span>
                    )}
                    <button
                      type="button"
                      aria-label={isSaved ? `إزالة ${r.title_ar} من المفضلة` : `إضافة ${r.title_ar} للمفضلة`}
                      onClick={(e) => {
                        e.stopPropagation();
                        triggerSave(r.recipe_id);
                      }}
                      className={`absolute top-3 left-3 flex h-9 w-9 items-center justify-center rounded-full bg-white/92 shadow-xs backdrop-blur-xs ${
                        isSaved ? "text-danger" : "text-muted hover:text-danger"
                      } ${popId === r.recipe_id ? "fw-pop" : ""}`}
                    >
                      <HeartIcon className="h-4.5 w-4.5" filled={isSaved} />
                    </button>
                  </div>
                  <div className="flex flex-1 flex-col justify-between gap-4 p-5">
                    <button type="button" onClick={() => setSelectedRecipe(r)} className="space-y-2.5 text-right">
                      <h3 className="text-lg font-extrabold text-ink group-hover:text-brand">{pickLocalized(lang, r.title_ar, r.title_en)}</h3>
                      <div className="flex flex-wrap items-center gap-2">
                        <AllergenSafetyPill hasVerifiedConstraints={verifiedSafe} />
                        <span className="rounded-full bg-surface-subtle px-2.5 py-1 text-xs font-semibold text-muted">
                          {r.ingredients.length} {lang === "en" ? "ingredients" : "مكوّن"}
                        </span>
                        {isCooked && (
                          <span className="rounded-full bg-safe-soft px-2.5 py-1 text-xs font-bold text-safe">
                            {t.cookedDone}
                          </span>
                        )}
                      </div>
                      {r.matched_pantry_slugs.length > 0 && (
                        <div className="space-y-1 pt-1">
                          <div className="flex justify-between text-xs font-bold text-safe">
                            <span>متوفر بمخزونك ({r.matched_pantry_slugs.length})</span>
                            <span>{coveragePct}%</span>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                            <div className="h-full rounded-full bg-safe" style={{ width: `${coveragePct}%` }} />
                          </div>
                        </div>
                      )}
                    </button>
                    <div className="flex items-center justify-between gap-2 border-t pt-3 text-xs font-bold">
                      <button
                        type="button"
                        onClick={() => setSelectedRecipe(r)}
                        className="text-brand hover:underline"
                      >
                        {t.detailsAndSteps}
                      </button>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onMarkCooked(r)}
                          className="inline-flex items-center gap-1 rounded-lg bg-safe-soft px-2.5 py-1 text-[11px] font-bold text-safe hover:bg-safe hover:text-white"
                        >
                          <CheckCircleIcon className="h-3.5 w-3.5" />
                          <span>{t.cookedToday}</span>
                        </button>
                        <button
                          type="button"
                          aria-label={`إخفاء ${r.title_ar}`}
                          onClick={() => triggerDislike(r)}
                          className="flex h-7 w-7 items-center justify-center rounded-lg border text-muted hover:border-danger/40 hover:text-danger"
                        >
                          <ThumbsDownIcon className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </>
      )}

      {!busy && pageCount > 1 && (
        <nav className="flex flex-wrap items-center justify-center gap-2 pt-2" aria-label="صفحات نتائج الوصفات">
          <button
            type="button"
            className="min-h-11 rounded-xl border bg-white px-4 text-sm font-semibold disabled:opacity-40"
            disabled={page === 1 || busy}
            onClick={() => setPage((current) => Math.max(1, current - 1))}
          >
            السابق
          </button>
          {Array.from({ length: pageCount }, (_, index) => index + 1).map((pageNumber) => (
            <button
              key={pageNumber}
              type="button"
              aria-current={page === pageNumber ? "page" : undefined}
              className={`min-h-11 min-w-11 rounded-xl border px-3.5 text-sm font-bold ${page === pageNumber ? "border-brand bg-brand text-white shadow-xs" : "bg-white text-ink hover:border-brand"}`}
              disabled={busy}
              onClick={() => setPage(pageNumber)}
            >
              {pageNumber}
            </button>
          ))}
          <button
            type="button"
            className="min-h-11 rounded-xl border bg-white px-4 text-sm font-semibold disabled:opacity-40"
            disabled={page === pageCount || busy}
            onClick={() => setPage((current) => Math.min(pageCount, current + 1))}
          >
            التالي
          </button>
        </nav>
      )}
      {selectedRecipe && (
        <RecipeDetailModal
          lang={lang}
          recipe={selectedRecipe}
          hasVerifiedConstraints={hasVerifiedConstraints || (res?.active_allergens.length ?? 0) > 0}
          isSaved={savedRecipeIds.has(selectedRecipe.recipe_id)}
          isCooked={cookedRecipeIds.has(selectedRecipe.recipe_id)}
          onToggleSave={onToggleSave}
          onMarkCooked={onMarkCooked}
          onToggleDislike={onToggleDislike}
          onAddShoppingNeeds={onAddShoppingNeeds}
          onOpenShoppingList={onOpenShoppingList}
          onClose={() => setSelectedRecipe(null)}
        />
      )}
    </div>
  );
}

function formatSourceTag(tag: string): string {
  const rawTag = tag.replace(/^[^:]+:/, "").replaceAll("-", "_");
  if (rawTag in ALLERGEN_LABELS) return ALLERGEN_LABELS[rawTag as AllergenCode];
  return rawTag.replaceAll("_", " ");
}

function extractBarcodeDigits(rawText: string): string | null {
  const trimmed = rawText.trim();
  const gs1Match = trimmed.match(/\/01\/(\d{8,14})(?:[/?#]|$)/);
  if (gs1Match) {
    const gtin = gs1Match[1];
    return gtin.length === 14 && gtin.startsWith("0") ? gtin.slice(1) : gtin;
  }
  const stripped = trimmed.replace(/[\s\-()]/g, "");
  if (/^\d{8,32}$/.test(stripped)) return stripped;
  const embedded = trimmed.match(/\b(\d{8,14})\b/);
  if (embedded) return embedded[1];
  return null;
}

function BarcodePanel({
  lang = "ar",
  token,
  onAddToInventory,
  onAddShoppingNeeds,
}: {
  lang?: Lang;
  token: string | null;
  onAddToInventory: (product: Product, barcode: string) => void;
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
}) {
  const isEn = lang === "en";
  const [ean, setEan] = useState("");
  const [res, setRes] = useState<BarcodeResult | null>(null);
  const [recordedPrice, setRecordedPrice] = useState<ProductPrice | null>(null);
  const [priceInput, setPriceInput] = useState("");
  const [packQtyInput, setPackQtyInput] = useState("1");
  const [packUnitInput, setPackUnitInput] = useState<"g" | "kg" | "ml" | "l" | "pcs">("pcs");
  const [priceBusy, setPriceBusy] = useState(false);
  const [lookupBusy, setLookupBusy] = useState(false);
  const [photoBusy, setPhotoBusy] = useState(false);
  const [manualName, setManualName] = useState("");
  const [barcodeFeedback, setBarcodeFeedback] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraReady, setCameraReady] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [cameras, setCameras] = useState<{ id: string; label: string }[]>([]);
  const [preferredCameraId, setPreferredCameraId] = useState<string | null>(null);
  const [torchSupported, setTorchSupported] = useState(false);
  const [torchOn, setTorchOn] = useState(false);
  const scannerRef = useRef<Html5QrcodeInstance | null>(null);
  const activeCameraIdRef = useRef<string | null>(null);
  const scannerTransitionRef = useRef<Promise<void>>(Promise.resolve());
  const lookupBarcodeRef = useRef<((code: string) => Promise<void>) | null>(null);
  const isEnRef = useRef(isEn);
  isEnRef.current = isEn;
  const photoInputRef = useRef<HTMLInputElement | null>(null);

  const lookupBarcode = useCallback(async (barcode: string) => {
    setErr(null);
    setRes(null);
    setRecordedPrice(null);
    setBarcodeFeedback(null);
    setManualName("");
    setLookupBusy(true);
    try {
      const found = await api.barcode(barcode.trim());
      setRes(found);
      if (found.product?.pack_size_value && found.product.pack_size_unit) {
        setPackQtyInput(found.product.pack_size_value);
        setPackUnitInput(found.product.pack_size_unit);
      }
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setLookupBusy(false);
    }
  }, []);
  lookupBarcodeRef.current = lookupBarcode;

  const barcodeVoice = useArabicVoiceInput((transcript) => {
    const digits = extractBarcodeDigits(transcript);
    if (digits) {
      setEan(digits);
      void lookupBarcode(digits);
    } else {
      setEan(transcript.replace(/\s+/g, ""));
    }
  }, token);

  const manualNameVoice = useArabicVoiceInput((transcript) => {
    setManualName(transcript.trim());
  }, token);

  const buildBarcodeFormats = async () => {
    const { Html5QrcodeSupportedFormats } = await import("html5-qrcode");
    return [
      Html5QrcodeSupportedFormats.EAN_13,
      Html5QrcodeSupportedFormats.EAN_8,
      Html5QrcodeSupportedFormats.UPC_A,
      Html5QrcodeSupportedFormats.UPC_E,
      Html5QrcodeSupportedFormats.UPC_EAN_EXTENSION,
      Html5QrcodeSupportedFormats.CODE_128,
      Html5QrcodeSupportedFormats.CODE_39,
      Html5QrcodeSupportedFormats.CODE_93,
      Html5QrcodeSupportedFormats.ITF,
      Html5QrcodeSupportedFormats.CODABAR,
      Html5QrcodeSupportedFormats.QR_CODE,
      Html5QrcodeSupportedFormats.DATA_MATRIX,
    ];
  };

  useEffect(() => {
    if (!cameraOpen) {
      setTorchSupported(false);
      setTorchOn(false);
      return;
    }

    let disposed = false;
    let scanner: Html5QrcodeInstance | null = null;

    const startTask = async () => {
      // Wait for any previous stop()/clear() transition to settle before starting.
      await scannerTransitionRef.current;
      if (disposed) return;

      try {
        const [{ Html5Qrcode }, formats] = await Promise.all([
          import("html5-qrcode"),
          buildBarcodeFormats(),
        ]);
        if (disposed) return;

        let chosenCameraId = preferredCameraId;
        if (!chosenCameraId) {
          try {
            const devices = await Html5Qrcode.getCameras();
            if (!disposed && devices.length > 0) {
              setCameras(devices);
              const rearMain =
                devices.find(
                  (d) =>
                    /back|rear|environment|خلف/i.test(d.label) &&
                    !/ultra|wide|macro|tele|0\.5/i.test(d.label),
                ) ??
                devices.find((d) => /back|rear|environment|خلف/i.test(d.label)) ??
                devices[devices.length - 1];
              chosenCameraId = rearMain.id;
            }
          } catch {
            // Camera labels may stay hidden until permission is granted; fall back to facingMode.
          }
        }
        activeCameraIdRef.current = chosenCameraId;
        if (disposed) return;

        const container = document.getElementById("barcode-camera");
        if (!container) return;

        const makeScanner = () =>
          new Html5Qrcode("barcode-camera", {
            formatsToSupport: formats,
            experimentalFeatures: { useBarCodeDetectorIfSupported: true },
            verbose: false,
          });

        const baseScanConfig = {
          fps: 15,
          aspectRatio: 1.777,
          disableFlip: false,
          qrbox: (viewfinderWidth: number, viewfinderHeight: number) => ({
            width: Math.min(Math.max(Math.floor(viewfinderWidth * 0.88), 220), 340),
            height: Math.min(Math.max(Math.floor(viewfinderHeight * 0.44), 110), 165),
          }),
        };

        let decodedOnce = false;
        const onDecoded = (decodedText: string) => {
          if (disposed || decodedOnce) return;
          const scannedBarcode = extractBarcodeDigits(decodedText);
          if (!scannedBarcode) {
            setCameraError(
              isEnRef.current
                ? "Scanned code is not a retail product barcode. Try focusing on the product digits."
                : "لم يكن الرمز المقروء باركودًا صالحًا للمنتج. وجّه الكاميرا إلى خطوط الباركود مرة أخرى.",
            );
            return;
          }
          decodedOnce = true;
          setEan(scannedBarcode);
          setCameraError(null);
          setCameraReady(false);
          setCameraOpen(false);
          void lookupBarcodeRef.current?.(scannedBarcode);
        };

        const onScanFail = () => {
          // Frames without a readable barcode are expected while scanning.
        };

        // html5-qrcode requires cameraIdOrConfig to be a string OR a 1-key object
        // ({ facingMode } or { deviceId }); passing width/height there throws and
        // permanently wedges the internal stateManager transition flag.
        const attempts: {
          source: string | MediaTrackConstraints;
          videoConstraints?: MediaTrackConstraints;
        }[] = [
          {
            source: chosenCameraId ? chosenCameraId : { facingMode: "environment" },
            videoConstraints: chosenCameraId
              ? { deviceId: { exact: chosenCameraId }, width: { ideal: 1280 }, height: { ideal: 720 } }
              : { facingMode: "environment", width: { ideal: 1280 }, height: { ideal: 720 } },
          },
          {
            source: { facingMode: "environment" },
          },
          {
            source: chosenCameraId ? chosenCameraId : { facingMode: "user" },
          },
        ];

        let activeScanner: Html5QrcodeInstance | null = null;
        let lastStartError: unknown = null;
        for (const attempt of attempts) {
          if (disposed) return;
          const candidate = makeScanner();
          scanner = candidate;
          scannerRef.current = candidate;
          try {
            await candidate.start(
              attempt.source,
              attempt.videoConstraints
                ? { ...baseScanConfig, videoConstraints: attempt.videoConstraints }
                : baseScanConfig,
              onDecoded,
              onScanFail,
            );
            activeScanner = candidate;
            break;
          } catch (attemptErr) {
            lastStartError = attemptErr;
            try {
              if (candidate.isScanning) {
                await candidate.stop();
              }
            } catch {
              // ignore cleanup errors on failed start
            }
            try {
              candidate.clear();
            } catch {
              // ignore cleanup errors on failed start
            }
            scanner = null;
            scannerRef.current = null;
          }
        }

        if (!activeScanner) {
          throw lastStartError ?? new Error("Camera could not be started");
        }
        if (disposed) {
          if (activeScanner.isScanning) {
            await activeScanner.stop().catch(() => undefined);
          }
          try {
            activeScanner.clear();
          } catch {
            // ignore cleanup errors
          }
          return;
        }
        setCameraReady(true);
        try {
          const caps = activeScanner.getRunningTrackCameraCapabilities();
          setTorchSupported(caps.torchFeature().isSupported());
        } catch {
          setTorchSupported(false);
        }
      } catch (error) {
        if (!disposed) {
          const details = error instanceof Error ? error.message : String(error);
          setCameraError(
            isEnRef.current
              ? `Could not start camera. Check permissions or use photo scan. ${details}`
              : `تعذر تشغيل الكاميرا. تحقق من الإذن أو استخدم خيار تصوير الباركود. ${details}`,
          );
          setCameraOpen(false);
        }
      }
    };

    const runPromise = startTask();
    scannerTransitionRef.current = runPromise;

    return () => {
      disposed = true;
      const activeScanner = scanner;
      scannerRef.current = null;
      scannerTransitionRef.current = scannerTransitionRef.current.then(async () => {
        if (!activeScanner) return;
        try {
          if (activeScanner.isScanning) {
            await activeScanner.stop();
          }
        } catch {
          // Scanner may already have stopped after a successful decode.
        }
        try {
          activeScanner.clear();
        } catch {
          // Cleanup can run after the camera failed to start.
        }
      });
    };
  }, [cameraOpen, preferredCameraId]);

  const handleToggleTorch = async () => {
    const activeScanner = scannerRef.current;
    if (!activeScanner || !torchSupported) return;
    try {
      const next = !torchOn;
      await activeScanner.getRunningTrackCameraCapabilities().torchFeature().apply(next);
      setTorchOn(next);
    } catch {
      setTorchSupported(false);
    }
  };

  const handleSwitchLens = () => {
    if (cameras.length < 2) return;
    const currentId = preferredCameraId ?? activeCameraIdRef.current;
    const idx = cameras.findIndex((c) => c.id === currentId);
    const nextCamera = cameras[(idx + 1) % cameras.length];
    setCameraReady(false);
    setTorchOn(false);
    setTorchSupported(false);
    setPreferredCameraId(nextCamera.id);
  };

  const handlePhotoScan = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setPhotoBusy(true);
    setCameraError(null);
    setErr(null);
    try {
      const [{ Html5Qrcode }, formats] = await Promise.all([
        import("html5-qrcode"),
        buildBarcodeFormats(),
      ]);
      const fileScanner = new Html5Qrcode("barcode-file-helper", {
        formatsToSupport: formats,
        experimentalFeatures: { useBarCodeDetectorIfSupported: true },
        verbose: false,
      });
      const decoded = await fileScanner.scanFile(file, false);
      try {
        fileScanner.clear();
      } catch {
        // ignore helper cleanup errors
      }
      const scannedBarcode = extractBarcodeDigits(decoded);
      if (!scannedBarcode) {
        setCameraError(
          isEn
            ? "Could not find product digits in the photo. Try a sharper close-up."
            : "لم نتمكن من قراءة أرقام باركود واضحة من الصورة. التقط صورة أقرب وأوضح.",
        );
        return;
      }
      setEan(scannedBarcode);
      setCameraOpen(false);
      await lookupBarcode(scannedBarcode);
    } catch {
      setCameraError(
        isEn
          ? "No readable barcode found in the photo. Ensure good lighting and straight angle."
          : "لم نجد باركود واضحًا في الصورة. تأكد من الإضاءة والتقط الصورة بشكل مستقيم.",
      );
    } finally {
      setPhotoBusy(false);
    }
  };

  const go = async (e: FormEvent) => {
    e.preventDefault();
    await lookupBarcode(ean);
  };
  const product = res?.product ?? null;
  const productImages = product
    ? [
        { label: "واجهة العبوة", url: product.image_front_url ?? product.image_url },
        { label: "صورة المكونات", url: product.image_ingredients_url },
        { label: "صورة القيم الغذائية", url: product.image_nutrition_url },
      ]
        .filter((image): image is { label: string; url: string } => image.url !== null)
        .filter((image, index, images) => images.findIndex((candidate) => candidate.url === image.url) === index)
    : [];

  return (
    <div className="fw-enter mx-auto w-full max-w-3xl space-y-6">
      <section className="fw-card space-y-5 p-5 sm:p-7">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <h2 className="text-2xl font-extrabold text-ink">{isEn ? "Barcode" : "الباركود"}</h2>
            <p className="text-sm text-muted">
              {isEn
                ? "Scan a package or enter its EAN to check ingredients & allergens."
                : "امسح العبوة أو أدخل رقمها لعرض المكونات وتصريحات الحساسية."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setCameraError(null);
                setCameraReady(false);
                setCameraOpen((open) => !open);
              }}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-brand bg-brand-soft/60 px-4 text-sm font-bold text-brand hover:bg-brand hover:text-white"
            >
              <CameraIcon className="h-4.5 w-4.5" />
              <span>
                {cameraOpen ? (isEn ? "Stop camera" : "إيقاف الكاميرا") : isEn ? "Live camera" : "مسح بالكاميرا"}
              </span>
            </button>
            <button
              type="button"
              disabled={photoBusy}
              onClick={() => photoInputRef.current?.click()}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border bg-white px-4 text-sm font-bold text-ink hover:border-brand hover:text-brand disabled:opacity-50"
            >
              <span>{photoBusy ? (isEn ? "Reading photo..." : "جاري القراءة...") : isEn ? "Scan from photo" : "التقط صورة"}</span>
            </button>
            <input
              ref={photoInputRef}
              type="file"
              accept="image/*"
              capture="environment"
              className="hidden"
              onChange={(e) => void handlePhotoScan(e)}
            />
          </div>
        </div>
        <div id="barcode-file-helper" className="hidden" aria-hidden="true" />

        <form onSubmit={go} className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5">
          <input
            inputMode="numeric"
            dir="ltr"
            className="fw-bare-input min-h-11 min-w-0 flex-1 px-3 font-mono text-base text-ink placeholder:text-muted/80"
            placeholder="6221007032700"
            value={
              (barcodeVoice.listening || barcodeVoice.transcribing) && barcodeVoice.interimText
                ? barcodeVoice.interimText
                : ean
            }
            readOnly={barcodeVoice.listening || barcodeVoice.transcribing}
            onChange={(e) => setEan(e.target.value)}
          />
          <InlineVoiceMicButton
            listening={barcodeVoice.listening}
            transcribing={barcodeVoice.transcribing}
            disabled={lookupBusy}
            onClick={barcodeVoice.toggleListening}
          />
          <button
            disabled={lookupBusy || barcodeVoice.listening || barcodeVoice.transcribing || !ean.trim()}
            className="min-h-11 shrink-0 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
          >
            {lookupBusy ? (isEn ? "Checking..." : "جاري الفحص...") : isEn ? "Check" : "فحص"}
          </button>
        </form>
        {barcodeVoice.voiceError && <Banner tone="danger">{barcodeVoice.voiceError}</Banner>}

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-semibold text-muted">أمثلة:</span>
          {SAMPLE_EGYPTIAN_BARCODES.map((sample) => (
            <button
              key={sample.code}
              type="button"
              onClick={() => {
                setEan(sample.code);
                void lookupBarcode(sample.code);
              }}
              className="rounded-full border bg-white px-3.5 py-1.5 font-semibold text-ink hover:border-brand hover:text-brand"
            >
              {sample.label} (<span className="font-mono">{sample.code}</span>)
            </button>
          ))}
        </div>

        {cameraOpen && (
          <div className="space-y-3 rounded-2xl border bg-canvas p-4">
            <div id="barcode-camera" className="min-h-44 overflow-hidden rounded-xl" />
            <div className="flex flex-wrap items-center justify-center gap-2">
              {cameras.length > 1 && (
                <button
                  type="button"
                  onClick={handleSwitchLens}
                  className="min-h-9 rounded-xl border bg-white px-3.5 text-xs font-bold text-ink hover:border-brand hover:text-brand"
                >
                  {isEn ? "Switch lens" : "تبديل العدسة"}
                </button>
              )}
              {torchSupported && (
                <button
                  type="button"
                  onClick={() => void handleToggleTorch()}
                  className={`min-h-9 rounded-xl border px-3.5 text-xs font-bold ${
                    torchOn ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                  }`}
                >
                  {torchOn ? (isEn ? "Flash ON" : "الفلاش يعمل") : isEn ? "Turn on flash" : "تشغيل الفلاش"}
                </button>
              )}
            </div>
            <p className="text-center text-xs font-medium text-muted" aria-live="polite">
              {cameraReady
                ? isEn
                  ? "Hold steady over barcode (supports EAN, UPC, Code128, ITF, QR). Blurry? Tap 'Scan from photo'."
                  : "ثبّت الكاميرا أمام الباركود (يدعم EAN وUPC وCode128 وITF وQR). لو مش واضح اضغط «التقط صورة»."
                : isEn
                  ? "Requesting camera permission..."
                  : "جارٍ طلب إذن الكاميرا وتشغيلها…"}
            </p>
          </div>
        )}
      </section>

      {cameraError && <Banner tone="warn">{cameraError}</Banner>}
      {err && <Banner tone="danger">{err}</Banner>}

      {lookupBusy && (
        <div className="fw-card space-y-4 p-6">
          <div className="flex gap-4">
            <div className="fw-skeleton h-24 w-24 rounded-2xl" />
            <div className="flex-1 space-y-3 pt-2">
              <div className="fw-skeleton h-5 w-1/2 rounded-lg" />
              <div className="fw-skeleton h-4 w-1/3 rounded-lg" />
            </div>
          </div>
          <div className="fw-skeleton h-20 w-full rounded-2xl" />
        </div>
      )}

      {!lookupBusy && product && res && (
        <article className="fw-card fw-enter space-y-6 p-6 sm:p-8">
          <header className="flex flex-wrap items-start gap-4">
            {(product.image_front_url ?? product.image_url) && (
              <img
                src={product.image_front_url ?? product.image_url ?? undefined}
                alt={`صورة عبوة ${product.name_ar}`}
                className="h-28 w-28 rounded-2xl border bg-canvas object-contain p-1"
                loading="lazy"
              />
            )}
            <div className="min-w-0 flex-1 space-y-1">
              <span className="inline-flex rounded-full bg-brand-soft px-3 py-0.5 text-xs font-bold text-brand">
                {res.is_estimated ? "بيانات تقديرية من Open Food Facts" : res.is_verified ? "✓ منتج موثق" : "مسجّل في الكتالوج"}
              </span>
              <h3 className="text-xl font-extrabold">{product.name_ar}</h3>
              {product.name_en && <p className="text-sm text-muted">{product.name_en}</p>}
              {product.brand && <p className="text-sm font-semibold text-ink/80">الماركة: {product.brand}</p>}
            </div>
          </header>

          {res.is_estimated && (
            <Banner tone="warn">
              قد تكون بيانات المصدر ناقصة أو غير دقيقة. راجع ملصق العبوة؛ غياب معلومات الحساسية لا يعني أن المنتج آمن منها.
            </Banner>
          )}

          <dl className="grid grid-cols-1 gap-3 rounded-2xl bg-surface-subtle/75 p-4 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs font-bold text-muted">حجم العبوة</dt>
              <dd className="mt-0.5 font-semibold">
                {product.pack_size_value !== null && product.pack_size_unit !== null
                  ? `${product.pack_size_value} ${product.pack_size_unit}`
                  : "غير متوفر في بيانات المصدر"}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-bold text-muted">قابلية التلف</dt>
              <dd className="mt-0.5 font-semibold">
                {product.is_perishable === null ? "غير محددة من المصدر" : product.is_perishable ? "قابل للتلف" : "غير قابل للتلف"}
              </dd>
            </div>
          </dl>

          {product.ingredients_text && (
            <section className="space-y-1.5">
              <h4 className="text-sm font-extrabold">المكونات كما وردت من المصدر</h4>
              <p className="rounded-2xl bg-canvas p-4 text-sm leading-7">{product.ingredients_text}</p>
            </section>
          )}

          <section className="space-y-2 rounded-2xl border p-4 text-sm">
            <h4 className="font-extrabold">بيانات الحساسية والإضافات المعلنة</h4>
            <p className="text-muted">
              <strong className="text-ink">مسببات حساسية معلنة:</strong>{" "}
              {product.source_allergens_tags.length
                ? product.source_allergens_tags.map(formatSourceTag).join("، ")
                : "لا تتوفر وسوم من المصدر"}
            </p>
            <p className="text-muted">
              <strong className="text-ink">آثار محتملة معلنة:</strong>{" "}
              {product.source_traces_tags.length
                ? product.source_traces_tags.map(formatSourceTag).join("، ")
                : "لا تتوفر وسوم من المصدر"}
            </p>
            <p className="text-muted">
              <strong className="text-ink">إضافات معلنة:</strong>{" "}
              {product.source_additives_tags.length
                ? product.source_additives_tags.map(formatSourceTag).join("، ")
                : "لا تتوفر وسوم من المصدر"}
            </p>
          </section>

          {productImages.length > 0 && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {productImages.map((image) => (
                <figure key={image.url} className="overflow-hidden rounded-2xl border bg-canvas/50">
                  <img src={image.url} alt={image.label} className="h-36 w-full object-contain p-2" loading="lazy" />
                  <figcaption className="border-t bg-white px-3 py-2 text-center text-xs font-semibold text-muted">
                    {image.label}
                  </figcaption>
                </figure>
              ))}
            </div>
          )}

          {(recordedPrice ?? res.latest_price) && (
            <p className="rounded-2xl bg-safe-soft/70 px-4 py-3 text-sm">
              آخر سعر مسجّل: <strong>{(recordedPrice ?? res.latest_price)!.price} {(recordedPrice ?? res.latest_price)!.currency}</strong> · رُصد في{" "}
              {new Date((recordedPrice ?? res.latest_price)!.observed_at).toLocaleDateString("ar-EG")} ·{" "}
              {(recordedPrice ?? res.latest_price)!.is_verified ? "موثق" : "مرصود من مستخدم"}
            </p>
          )}

          {barcodeFeedback && <Banner tone="ok">{barcodeFeedback}</Banner>}

          <div className="grid grid-cols-1 gap-3 pt-1 sm:grid-cols-2">
            <button
              type="button"
              onClick={() => onAddToInventory(product, res.barcode)}
              className="min-h-12 rounded-xl bg-brand px-5 text-sm font-bold text-white shadow-sm hover:bg-brand-hover"
            >
              + أضف لمخزوني المنزلي
            </button>
            <button
              type="button"
              onClick={() => {
                onAddShoppingNeeds([
                  {
                    name_ar: product.name_ar,
                    quantity: product.pack_size_value ?? "1",
                    unit_label: product.pack_size_unit ? UNIT_LABELS[product.pack_size_unit] : "عبوة",
                    note: product.brand ? `ماركة ${product.brand}` : "",
                    source: "barcode",
                    barcode: res.barcode,
                  },
                ]);
                setBarcodeFeedback(`✓ أُضيف «${product.name_ar}» إلى قائمة مشترياتك.`);
              }}
              className="min-h-12 rounded-xl border-2 border-brand px-5 text-sm font-bold text-brand hover:bg-brand-soft"
            >
              أضف لقائمة مشترياتي
            </button>
          </div>

          {token && product.id && (
            <details className="rounded-2xl border bg-surface-subtle/60 p-4">
              <summary className="cursor-pointer text-xs font-bold text-brand">
                تسجيل سعر العبوة محليًا (ج.م)
              </summary>
              <form
                onSubmit={async (event) => {
                  event.preventDefault();
                  if (!product.id || !priceInput.trim()) return;
                  setPriceBusy(true);
                  setErr(null);
                  try {
                    const saved = await api.submitPrice(
                      {
                        product_id: product.id,
                        price: priceInput.trim(),
                        currency: "EGP",
                        package_quantity: packQtyInput.trim() || "1",
                        unit: packUnitInput,
                      },
                      token,
                    );
                    setRecordedPrice(saved);
                    setPriceInput("");
                    setBarcodeFeedback("شكرًا! تم حفظ السعر المحلي للعبوة بنجاح.");
                  } catch (priceErr) {
                    setErr((priceErr as Error).message);
                  } finally {
                    setPriceBusy(false);
                  }
                }}
                className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-4"
              >
                <input
                  type="number"
                  min="0.5"
                  step="0.25"
                  required
                  placeholder="السعر بالجنيه"
                  className="min-h-11 rounded-xl border bg-white px-3 text-sm"
                  value={priceInput}
                  onChange={(e) => setPriceInput(e.target.value)}
                />
                <input
                  type="number"
                  min="0.01"
                  step="0.01"
                  required
                  placeholder="حجم العبوة"
                  className="min-h-11 rounded-xl border bg-white px-3 text-sm"
                  value={packQtyInput}
                  onChange={(e) => setPackQtyInput(e.target.value)}
                />
                <select
                  aria-label="وحدة العبوة"
                  className="min-h-11 rounded-xl border bg-white px-3 text-sm"
                  value={packUnitInput}
                  onChange={(e) => setPackUnitInput(e.target.value as "g" | "kg" | "ml" | "l" | "pcs")}
                >
                  <option value="g">جرام</option>
                  <option value="kg">كجم</option>
                  <option value="ml">ملليلتر</option>
                  <option value="l">لتر</option>
                  <option value="pcs">قطعة</option>
                </select>
                <button
                  type="submit"
                  disabled={priceBusy || !priceInput.trim()}
                  className="min-h-11 rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                >
                  {priceBusy ? "جاري الحفظ…" : "حفظ السعر"}
                </button>
              </form>
            </details>
          )}

          <footer className="space-y-1 border-t pt-4 text-xs text-muted">
            {product.source_url && (
              <a href={product.source_url} target="_blank" rel="noreferrer" className="font-semibold text-brand underline">
                عرض صفحة المنتج في Open Food Facts ↗
              </a>
            )}
            {product.image_attribution && (
              <p>إسناد الصورة: {product.image_attribution}{product.image_license ? ` · الترخيص: ${product.image_license}` : ""}</p>
            )}
          </footer>
        </article>
      )}
      {!lookupBusy && res && !res.product && (
        <section className="fw-card fw-enter space-y-4 border-brand/30 p-6">
          <div className="space-y-1">
            <h3 className="text-lg font-extrabold text-ink">
              {isEn ? "Product not yet in database" : "المنتج غير مسجّل بعد في قاعدة البيانات"}
            </h3>
            <p className="text-sm text-muted">
              {res.notice ??
                (isEn
                  ? `Barcode ${res.barcode} was read cleanly! Name it below to add it to your Pantry or Shopping List.`
                  : `تمت قراءة الباركود ${res.barcode} بنجاح! اكتب اسم المنتج لإضافته مباشرة لمخزونك أو مشترياتك.`)}
            </p>
          </div>
          <div className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5">
            <input
              className="fw-bare-input min-h-10 min-w-0 flex-1 px-3 text-sm text-ink placeholder:text-muted/80"
              placeholder={isEn ? "Product name (e.g. Local white cheese)" : "اسم المنتج (مثال: جبنة بيضاء محلية)"}
              value={
                (manualNameVoice.listening || manualNameVoice.transcribing) && manualNameVoice.interimText
                  ? manualNameVoice.interimText
                  : manualName
              }
              readOnly={manualNameVoice.listening || manualNameVoice.transcribing}
              onChange={(e) => setManualName(e.target.value)}
            />
            <InlineVoiceMicButton
              listening={manualNameVoice.listening}
              transcribing={manualNameVoice.transcribing}
              disabled={false}
              onClick={manualNameVoice.toggleListening}
            />
          </div>
          {manualNameVoice.voiceError && <Banner tone="danger">{manualNameVoice.voiceError}</Banner>}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <button
              type="button"
              disabled={!manualName.trim()}
              onClick={() => {
                const draftName = manualName.trim();
                onAddToInventory(
                  {
                    id: null,
                    barcode: res.barcode,
                    name_ar: draftName,
                    name_en: null,
                    brand: null,
                    category: "uncategorized",
                    pack_size_value: null,
                    pack_size_unit: null,
                    pack_size_canonical_g_ml: null,
                    is_perishable: null,
                    image_url: null,
                    image_front_url: null,
                    image_ingredients_url: null,
                    image_nutrition_url: null,
                    image_license: null,
                    image_attribution: null,
                    ingredients_text: null,
                    ingredients_text_en: null,
                    ingredients_text_ar: null,
                    source_additives_tags: [],
                    source_allergens_tags: [],
                    source_traces_tags: [],
                    data_source: "manual",
                    source_url: null,
                    is_estimated: false,
                    is_verified: false,
                  },
                  res.barcode,
                );
              }}
              className="min-h-11 rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
            >
              {isEn ? "+ Add to Pantry" : "+ أضف لمخزوني"}
            </button>
            <button
              type="button"
              disabled={!manualName.trim()}
              onClick={() => {
                const draftName = manualName.trim();
                onAddShoppingNeeds([
                  {
                    name_ar: draftName,
                    quantity: "1",
                    unit_label: isEn ? "pack" : "عبوة",
                    note: `Barcode ${res.barcode}`,
                    source: "barcode",
                    barcode: res.barcode,
                  },
                ]);
                setBarcodeFeedback(
                  isEn
                    ? `Added "${draftName}" to your Shopping List.`
                    : `أُضيف «${draftName}» إلى قائمة مشترياتك.`,
                );
              }}
              className="min-h-11 rounded-xl border-2 border-brand px-4 text-sm font-bold text-brand hover:bg-brand-soft disabled:opacity-40"
            >
              {isEn ? "+ Add to Shopping" : "+ أضف لقائمة مشترياتي"}
            </button>
          </div>
          {barcodeFeedback && <Banner tone="ok">{barcodeFeedback}</Banner>}
        </section>
      )}
    </div>
  );
}

const QUICK_PANTRY_SEARCH_CHIPS = ["لبن", "بيض", "أرز", "دجاج", "طماطم", "بصل", "بطاطس", "ثوم", "جبن", "زيت"];

const DEDUCT_REASON_LABELS: { value: ConsumptionLog["event_type"]; label: string }[] = [
  { value: "cooked", label: "طهيت به" },
  { value: "consumed_raw", label: "استهلاك مباشر" },
  { value: "wasted_expired", label: "تالف / انتهت صلاحيته" },
];

function freshnessBarPercent(batch: InventoryBatch): { pct: number; colorClass: string } {
  if (batch.derived_expiry_status === "expired") return { pct: 100, colorClass: "bg-danger" };
  if (batch.derived_expiry_status === "unknown" || batch.days_until_expiry === null) {
    return { pct: 45, colorClass: "bg-brand/60" };
  }
  const clamped = Math.max(8, Math.min(100, Math.round((batch.days_until_expiry / 14) * 100)));
  if (batch.days_until_expiry <= 3) return { pct: clamped, colorClass: "bg-brand" };
  return { pct: clamped, colorClass: "bg-safe" };
}

function InventoryPanel({
  lang = "ar",
  token,
  householdId,
  refreshKey = 0,
  barcodePrefill,
  onConsumePrefill,
  onOpenAccountSetup,
  onAddShoppingNeeds,
  onCookWithIngredient,
  onBuyInStore,
}: {
  lang?: Lang;
  token: string | null;
  householdId: string | null;
  refreshKey?: number;
  barcodePrefill: BarcodeInventoryPrefill | null;
  onConsumePrefill: () => void;
  onOpenAccountSetup: () => void;
  onAddShoppingNeeds: (items: NewShoppingNeedInput[]) => void;
  onCookWithIngredient: (ingredientNameAr: string) => void;
  onBuyInStore?: (itemName: string) => void;
}) {
  const t = COPY[lang];
  const isEn = lang === "en";
  const [batches, setBatches] = useState<InventoryBatch[]>([]);
  const [ingredientNames, setIngredientNames] = useState<Record<string, string>>({});
  const [loadState, setLoadState] = useState<HouseholdLoadState>("idle");
  const [storageFilter, setStorageFilter] = useState<StorageLocation | "all">("all");
  const [query, setQuery] = useState("");
  const [ingredients, setIngredients] = useState<Ingredient[]>([]);
  const [selectedIngredient, setSelectedIngredient] = useState<Ingredient | null>(null);
  const [customDraftName, setCustomDraftName] = useState<string | null>(null);
  const [customUnit, setCustomUnit] = useState<CanonicalUnit | "kg" | "l">("g");
  const [hasSearched, setHasSearched] = useState(false);
  const [linkedScan, setLinkedScan] = useState<BarcodeInventoryPrefill | null>(null);
  const [quantity, setQuantity] = useState("");
  const [storageLocation, setStorageLocation] = useState<StorageLocation>("fridge");
  const [expiresAt, setExpiresAt] = useState("");
  const [expiryConfirmed, setExpiryConfirmed] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const runIngredientLookup = useCallback(async (searchTerm: string) => {
    const cleaned = searchTerm.trim();
    if (!cleaned) {
      setIngredients([]);
      setHasSearched(false);
      return;
    }
    setBusy("search");
    setError(null);
    setHasSearched(true);
    try {
      const results = await api.ingredients(cleaned, 12);
      setIngredientNames((current) => {
        const next = { ...current };
        for (const item of results) next[item.id] = item.name_ar;
        return next;
      });
      setIngredients(results);
      if (results.length === 0) {
        setNotice(
          isEn
            ? `No catalog match for "${cleaned}". You can add it directly as a custom pantry item below.`
            : `لا يوجد تطابق في الكتالوج لـ «${cleaned}» — يمكنك إضافته فورًا كمكوّن مخصص لمخزونك بالأسفل.`,
        );
      }
    } catch (requestError) {
      setError(inventoryErrorMessage(requestError));
    } finally {
      setBusy(null);
    }
  }, [isEn]);

  const pantryVoice = useArabicVoiceInput((transcript) => {
    setQuery(transcript);
    setSelectedIngredient(null);
    setCustomDraftName(null);
    setNotice(null);
    void runIngredientLookup(transcript);
  }, token);

  useEffect(() => {
    if (!barcodePrefill) return;
    setLinkedScan(barcodePrefill.product ? barcodePrefill : null);
    setSelectedIngredient(null);
    setExpiresAt("");
    setExpiryConfirmed(false);
    const initialQty =
      barcodePrefill.suggestedQuantity ??
      barcodePrefill.product?.pack_size_canonical_g_ml ??
      barcodePrefill.product?.pack_size_value ??
      "";
    setQuantity(initialQty);
    const rawName = barcodePrefill.suggestedName ?? barcodePrefill.product?.name_ar ?? barcodePrefill.product?.name_en ?? "";
    const candidateQuery = rawName.split(/[،,\-()]/)[0]?.trim() ?? "";
    setQuery(candidateQuery);
    onConsumePrefill();
    if (candidateQuery) void runIngredientLookup(candidateQuery);
  }, [barcodePrefill, onConsumePrefill, runIngredientLookup]);

  useEffect(() => {
    let cancelled = false;
    if (!token || !householdId) {
      setBatches([]);
      setLoadState("idle");
      return;
    }

    setLoadState("loading");
    api
      .ingredients("", 100)
      .then((items) => {
        if (cancelled) return;
        setIngredientNames((current) => {
          const next = { ...current };
          for (const item of items) next[item.id] = item.name_ar;
          return next;
        });
      })
      .catch(() => undefined);
    api
      .inventory(householdId, token)
      .then((items) => {
        if (cancelled) return;
        setBatches(items);
        setLoadState("ready");
      })
      .catch(() => {
        if (cancelled) return;
        setLoadState("error");
      });

    return () => {
      cancelled = true;
    };
  }, [householdId, token, refreshKey]);

  const searchIngredients = async (event: FormEvent) => {
    event.preventDefault();
    setNotice(null);
    setSelectedIngredient(null);
    setCustomDraftName(null);
    await runIngredientLookup(query);
  };

  const selectIngredient = (ingredient: Ingredient) => {
    setSelectedIngredient(ingredient);
    setCustomDraftName(null);
    setIngredientNames((current) => ({ ...current, [ingredient.id]: ingredient.name_ar }));
    setStorageLocation(ingredient.default_storage);
    setIngredients([]);
    setNotice(null);
  };

  const startCustomItem = (name: string) => {
    const cleaned = name.trim();
    if (!cleaned) return;
    setSelectedIngredient(null);
    setCustomDraftName(cleaned);
    setCustomUnit("pcs");
    setIngredients([]);
    setNotice(null);
  };

  const addBatch = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !householdId || (!selectedIngredient && !customDraftName) || !quantity.trim()) return;
    setBusy("add");
    setError(null);
    setNotice(null);
    try {
      const batch = await api.addInventoryBatch(
        householdId,
        customDraftName
          ? {
              custom_item_name: customDraftName.trim(),
              product_id: linkedScan?.product?.id ?? null,
              quantity: quantity.trim(),
              unit: customUnit,
              storage_location: storageLocation,
              expires_at: expiresAt || null,
              verification_status: expiresAt && expiryConfirmed ? "user_confirmed" : "unverified",
              identity_confidence: linkedScan?.product ? "barcode_matched" : "manual",
              source: linkedScan?.product ? "barcode" : "manual",
            }
          : {
              ingredient_id: selectedIngredient!.id,
              product_id: linkedScan?.product?.id ?? null,
              quantity: quantity.trim(),
              unit: selectedIngredient!.canonical_unit,
              storage_location: storageLocation,
              expires_at: expiresAt || null,
              verification_status: expiresAt && expiryConfirmed ? "user_confirmed" : "unverified",
              identity_confidence: linkedScan?.product ? "barcode_matched" : "manual",
              source: linkedScan?.product ? "barcode" : "manual",
            },
        token,
      );
      setBatches((current) => [...current, batch]);
      setSelectedIngredient(null);
      setCustomDraftName(null);
      setHasSearched(false);
      setLinkedScan(null);
      setQuery("");
      setQuantity("");
      setExpiresAt("");
      setExpiryConfirmed(false);
      setNotice(isEn ? "✓ Added item to your household pantry." : "✓ تمت إضافة المادة إلى مخزون أسرتك بنجاح.");
    } catch (requestError) {
      setError(inventoryErrorMessage(requestError));
    } finally {
      setBusy(null);
    }
  };

  const deleteBatch = async (batch: InventoryBatch) => {
    if (!token || !householdId) return;
    setBusy(`delete-${batch.id}`);
    setError(null);
    setNotice(null);
    try {
      await api.deleteInventoryBatch(householdId, batch.id, token);
      setBatches((current) => current.filter((item) => item.id !== batch.id));
      setNotice(isEn ? "✓ Removed batch from pantry." : "✓ تم حذف المادة من مخزونك.");
    } catch (requestError) {
      setError(
        requestError instanceof ApiError && requestError.status === 409
          ? isEn
            ? "This batch has consumption logs; deduct its remaining quantity instead."
            : "هذه المادة لها سجل استهلاك؛ استخدم خصم الكمية بدلًا من الحذف."
          : inventoryErrorMessage(requestError),
      );
    } finally {
      setBusy(null);
    }
  };

  const updateBatch = async (event: FormEvent<HTMLFormElement>, batch: InventoryBatch) => {
    event.preventDefault();
    if (!token || !householdId) return;
    const values = new FormData(event.currentTarget);
    const expiry = String(values.get("expires_at") ?? "") || null;
    const confirmed = values.get("expiry-confirmed") === "on";
    const location = String(values.get("storage_location")) as StorageLocation;
    setBusy(`update-${batch.id}`);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.updateInventoryBatch(
        householdId,
        batch.id,
        {
          expires_at: expiry,
          storage_location: location,
          verification_status: expiry && confirmed ? "user_confirmed" : "unverified",
        },
        token,
      );
      setBatches((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      setNotice("✓ تم تحديث بيانات المادة.");
    } catch (requestError) {
      setError(inventoryErrorMessage(requestError));
    } finally {
      setBusy(null);
    }
  };

  const markOpened = async (batch: InventoryBatch) => {
    if (!token || !householdId) return;
    setBusy(`open-${batch.id}`);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.updateInventoryBatch(
        householdId,
        batch.id,
        { opened_at: new Date().toISOString() },
        token,
      );
      setBatches((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      setNotice("✓ تم تسجيل فتح العبوة.");
    } catch (requestError) {
      setError(inventoryErrorMessage(requestError));
    } finally {
      setBusy(null);
    }
  };

  const executeDeduction = async (
    batch: InventoryBatch,
    amount: string,
    eventType: ConsumptionLog["event_type"],
  ) => {
    if (!token || !householdId || batch.derived_expiry_status !== "valid") return;
    if (!/^\d+(?:\.\d{1,3})?$/.test(amount) || !/[1-9]/.test(amount)) {
      setError("أدخل كمية أكبر من صفر وبحد أقصى ثلاث منازل عشرية.");
      return;
    }

    setBusy(`deduct-${batch.id}`);
    setError(null);
    setNotice(null);
    try {
      const result = await api.deductInventoryBatch(
        householdId,
        {
          inventory_batch_id: batch.id,
          event_type: eventType,
          qty_deducted: amount,
          canonical_unit: batch.canonical_unit,
          is_confirmed: true,
        },
        token,
      );
      setBatches((current) => current.map((item) => (item.id === result.batch.id ? result.batch : item)));
      setNotice("✓ تم تأكيد الخصم وتسجيل الاستهلاك.");
    } catch (requestError) {
      setError(inventoryErrorMessage(requestError));
    } finally {
      setBusy(null);
    }
  };

  const deductBatch = async (event: FormEvent<HTMLFormElement>, batch: InventoryBatch) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const amount = String(values.get("quantity") ?? "").trim();
    const eventType = String(values.get("event_type") ?? "cooked") as ConsumptionLog["event_type"];
    await executeDeduction(batch, amount, eventType);
    form.reset();
  };

  if (!token || !householdId) {
    return (
      <div className="fw-card fw-enter mx-auto max-w-2xl space-y-4 p-8 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-brand-soft text-brand">
          <ArchiveBoxIcon className="h-6 w-6" />
        </div>
        <h2 className="text-xl font-extrabold">مخزونك المنزلي</h2>
        <p className="mx-auto max-w-md text-sm text-muted">
          سجّل الدخول وأنشئ أسرتك لمتابعة ما في ثلاجتك وخزانة مطبخك وتنبيهات الصلاحية.
        </p>
        <button
          type="button"
          onClick={onOpenAccountSetup}
          className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover"
        >
          تسجيل الدخول وإعداد الأسرة
        </button>
      </div>
    );
  }

  const activeBatches = batches.filter((batch) => Number(batch.canonical_qty) > 0);
  const filteredActiveBatches =
    storageFilter === "all" ? activeBatches : activeBatches.filter((batch) => batch.storage_location === storageFilter);
  const emptyBatches = batches.filter((batch) => Number(batch.canonical_qty) <= 0);
  const nearExpiryBatches = activeBatches.filter(
    (batch) => batch.derived_expiry_status === "valid" && batch.days_until_expiry !== null && batch.days_until_expiry <= 3,
  );

  return (
    <div className="fw-enter mx-auto w-full max-w-5xl space-y-6">
      {nearExpiryBatches.length > 0 && (
        <section className="space-y-3 rounded-2xl border border-brand/30 bg-brand-soft p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-extrabold text-brand">قريب الانتهاء ({nearExpiryBatches.length})</h2>
            <span className="text-xs text-muted">اضغط لاقتراح وصفات</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {nearExpiryBatches.map((batch) => {
              const label = batch.ingredient_name_ar ?? ingredientNames[batch.ingredient_id] ?? "مكوّن";
              return (
                <button
                  key={batch.id}
                  type="button"
                  onClick={() => onCookWithIngredient(label)}
                  className="rounded-xl border bg-white px-3.5 py-2 text-xs font-bold text-ink hover:border-brand hover:text-brand"
                >
                  {label} ({batch.days_until_expiry === 0 ? "ينتهي اليوم" : `باقي ${batch.days_until_expiry} يوم`})
                </button>
              );
            })}
          </div>
        </section>
      )}

      <section className="fw-card space-y-5 p-5 sm:p-7">
        <div className="space-y-1">
          <h2 className="text-2xl font-extrabold text-ink">{t.inventoryTitle}</h2>
          <p className="text-sm text-muted">{t.inventorySubtitle}</p>
        </div>

        {linkedScan?.product && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand/30 bg-brand-soft px-4 py-3.5 text-xs text-ink">
            <div className="space-y-0.5">
              <span className="font-bold text-brand">منتج ممسوح بالباركود: {linkedScan.product.name_ar}</span>
              {linkedScan.barcode && <span className="mr-2 font-mono text-muted" dir="ltr">({linkedScan.barcode})</span>}
              <p className="text-muted">الباركود يوثق هوية العبوة فقط؛ اختر المكوّن الأساسي وأكد تاريخ الصلاحية المطبوع.</p>
            </div>
            <button
              type="button"
              onClick={() => setLinkedScan(null)}
              className="rounded-xl border bg-white px-3 py-1.5 font-bold text-muted hover:text-ink"
            >
              إلغاء الربط
            </button>
          </div>
        )}

        <form onSubmit={searchIngredients} className="fw-search-shell flex items-center gap-1.5 rounded-2xl p-1.5">
          <span className="flex h-10 w-9 shrink-0 items-center justify-center text-brand/80" aria-hidden="true">
            <SearchIcon className="h-4.5 w-4.5" />
          </span>
          <label htmlFor="ingredient-search" className="sr-only">
            {isEn ? "Search ingredient" : "ابحث عن مكون"}
          </label>
          <input
            id="ingredient-search"
            className="fw-bare-input min-h-10 min-w-0 flex-1 px-1 text-sm text-ink placeholder:text-muted/80 sm:text-base"
            placeholder={
              isEn
                ? "Search or type any item (e.g. milk, chicken, rumi cheese)…"
                : "ابحث أو اكتب أي صنف (مثال: لبن، وراك، ملوخية، جبنة رومي)…"
            }
            value={
              (pantryVoice.listening || pantryVoice.transcribing) && pantryVoice.interimText
                ? pantryVoice.interimText
                : query
            }
            readOnly={pantryVoice.listening || pantryVoice.transcribing}
            onChange={(event) => {
              setQuery(event.target.value);
              if (!event.target.value.trim()) setHasSearched(false);
            }}
          />
          <InlineVoiceMicButton
            listening={pantryVoice.listening}
            transcribing={pantryVoice.transcribing}
            disabled={busy !== null}
            onClick={pantryVoice.toggleListening}
          />
          <button
            type="submit"
            disabled={busy !== null || pantryVoice.listening || pantryVoice.transcribing || !query.trim()}
            className="min-h-10 shrink-0 rounded-xl bg-brand px-5 text-sm font-bold text-white shadow-xs hover:bg-brand-hover disabled:opacity-50"
          >
            {busy === "search" ? (isEn ? "Searching…" : "جاري البحث…") : isEn ? "Search" : "بحث"}
          </button>
        </form>
        {pantryVoice.voiceError && <Banner tone="danger">{pantryVoice.voiceError}</Banner>}

        <div className="flex flex-wrap gap-2">
          {QUICK_PANTRY_SEARCH_CHIPS.map((chip) => (
            <button
              key={chip}
              type="button"
              onClick={() => {
                setQuery(chip);
                setSelectedIngredient(null);
                setCustomDraftName(null);
                void runIngredientLookup(chip);
              }}
              className="rounded-full border bg-white px-3.5 py-1.5 text-xs font-semibold text-ink hover:border-brand hover:bg-brand-soft/60 hover:text-brand"
            >
              + {chip}
            </button>
          ))}
        </div>

        {ingredients.length > 0 && (
          <ul className="grid max-h-60 grid-cols-1 gap-2 overflow-auto sm:grid-cols-2">
            {ingredients.map((ingredient) => (
              <li key={ingredient.id}>
                <button
                  type="button"
                  onClick={() => selectIngredient(ingredient)}
                  className="w-full rounded-2xl border bg-canvas/50 p-3.5 text-right hover:border-brand hover:bg-brand-soft/40"
                >
                  <span className="block font-bold text-ink">
                    {pickLocalized(lang, ingredient.name_ar, ingredient.name_en)}
                  </span>
                  <span className="text-xs text-muted">
                    {ingredient.name_en} · {isEn ? "Unit:" : "الوحدة:"} {getUnitLabel(ingredient.canonical_unit, lang)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}

        {hasSearched && query.trim() && !selectedIngredient && !customDraftName && (
          <button
            type="button"
            onClick={() => startCustomItem(query)}
            className="flex min-h-11 w-full items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-brand/50 bg-brand-soft/45 px-4 text-sm font-extrabold text-brand hover:bg-brand-soft"
          >
            <span>
              {isEn
                ? `+ Add "${query.trim()}" as a custom pantry item`
                : `+ أضف «${query.trim()}» كمكوّن مخصص لمخزونك`}
            </span>
          </button>
        )}

        {(selectedIngredient || customDraftName) && (
          <form onSubmit={addBatch} className="space-y-4 rounded-2xl border bg-canvas/80 p-5">
            <div className="flex items-center justify-between gap-2">
              <div>
                <p className="text-base font-extrabold text-brand">
                  {customDraftName
                    ? customDraftName
                    : pickLocalized(lang, selectedIngredient!.name_ar, selectedIngredient!.name_en)}
                </p>
                {customDraftName && (
                  <p className="text-[11px] font-semibold text-muted">
                    {isEn
                      ? "Custom item — NOT automatically treated as allergen-free (stays UNKNOWN for safety)."
                      : "مكوّن مخصص — يُحفظ بمخزونك ولا يُعامل كخالي من الحساسية تلقائيًا."}
                  </p>
                )}
              </div>
              <button
                type="button"
                onClick={() => {
                  setSelectedIngredient(null);
                  setCustomDraftName(null);
                }}
                className="text-xs font-bold text-muted underline"
              >
                {isEn ? "Change item" : "تغيير الصنف"}
              </button>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1.5">
                <label htmlFor="inventory-quantity" className="block text-sm font-bold">
                  {isEn ? "Quantity" : "الكمية"}
                </label>
                <input
                  id="inventory-quantity"
                  type="number"
                  min="0.001"
                  step="0.001"
                  required
                  className="min-h-12 w-full rounded-xl border bg-white px-4 font-semibold"
                  value={quantity}
                  onChange={(event) => setQuantity(event.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="inventory-unit" className="block text-sm font-bold">
                  {isEn ? "Unit" : "الوحدة"}
                </label>
                {customDraftName ? (
                  <select
                    id="inventory-unit"
                    className="min-h-12 w-full rounded-xl border bg-white px-3.5 text-sm font-semibold"
                    value={customUnit}
                    onChange={(event) => setCustomUnit(event.target.value as CanonicalUnit | "kg" | "l")}
                  >
                    <option value="pcs">{isEn ? "Piece / Pack" : "قطعة / عبوة"}</option>
                    <option value="g">{isEn ? "Gram (g)" : "جرام"}</option>
                    <option value="kg">{isEn ? "Kilogram (kg)" : "كيلو جرام"}</option>
                    <option value="ml">{isEn ? "Milliliter (ml)" : "ملليلتر"}</option>
                    <option value="l">{isEn ? "Liter (l)" : "لتر"}</option>
                  </select>
                ) : (
                  <input
                    id="inventory-unit"
                    readOnly
                    className="min-h-12 w-full rounded-xl border bg-surface-subtle px-4 text-sm font-semibold text-muted"
                    value={getUnitLabel(selectedIngredient!.canonical_unit, lang)}
                  />
                )}
              </div>
              <div className="space-y-1.5">
                <label htmlFor="inventory-storage" className="block text-sm font-bold">
                  {isEn ? "Storage" : "مكان التخزين"}
                </label>
                <select
                  id="inventory-storage"
                  className="min-h-12 w-full rounded-xl border bg-white px-3.5 text-sm font-semibold"
                  value={storageLocation}
                  onChange={(event) => setStorageLocation(event.target.value as StorageLocation)}
                >
                  {Object.entries(STORAGE_LABELS).map(([location]) => (
                    <option key={location} value={location}>
                      {getStorageLabel(location as StorageLocation, lang)}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {(() => {
              const effUnit = customDraftName ? customUnit : selectedIngredient!.canonical_unit;
              const presets =
                effUnit === "pcs"
                  ? [
                      { label: isEn ? "1 pc" : "1 عبوة", val: "1" },
                      { label: isEn ? "4 pcs" : "4 قطع", val: "4" },
                      { label: isEn ? "6 pcs" : "6 قطع", val: "6" },
                      { label: isEn ? "12 pcs" : "12 قطعة", val: "12" },
                    ]
                  : effUnit === "kg" || effUnit === "l"
                    ? [
                        { label: "0.5", val: "0.5" },
                        { label: "1", val: "1" },
                        { label: "2", val: "2" },
                      ]
                    : effUnit === "ml"
                      ? [
                          { label: isEn ? "250 ml" : "250 مل", val: "250" },
                          { label: isEn ? "500 ml" : "500 مل", val: "500" },
                          { label: isEn ? "1000 ml" : "1 لتر (1000 مل)", val: "1000" },
                        ]
                      : [
                          { label: isEn ? "250 g" : "250 جم", val: "250" },
                          { label: isEn ? "500 g" : "500 جم", val: "500" },
                          { label: isEn ? "1000 g" : "1 كجم (1000 جم)", val: "1000" },
                        ];
              return (
                <div className="flex flex-wrap gap-2 text-xs">
                  {presets.map((preset) => (
                    <button
                      key={preset.val}
                      type="button"
                      onClick={() => setQuantity(preset.val)}
                      className="rounded-xl border bg-white px-3 py-1.5 font-bold text-ink hover:border-brand hover:text-brand"
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              );
            })()}

            <div className="space-y-2">
              <label htmlFor="inventory-expiry" className="block text-sm font-bold">تاريخ الصلاحية المطبوع (اختياري)</label>
              <input
                id="inventory-expiry"
                type="date"
                className="min-h-12 w-full rounded-xl border bg-white px-4"
                value={expiresAt}
                onChange={(event) => setExpiresAt(event.target.value)}
              />
              <label className="flex cursor-pointer items-start gap-2.5 pt-1 text-sm text-muted">
                <input
                  type="checkbox"
                  checked={expiryConfirmed}
                  disabled={!expiresAt}
                  onChange={(event) => setExpiryConfirmed(event.target.checked)}
                  className="mt-1 h-4 w-4 accent-brand"
                />
                <span>تحققت بنفسي من التاريخ المطبوع على العبوة</span>
              </label>
            </div>
            <p className="text-xs text-muted">مسح الباركود لا يؤكد تاريخ الصلاحية تلقائيًا؛ بدون تأكيدك يظل وضع الصلاحية «غير مؤكد».</p>
            <button
              type="submit"
              disabled={busy !== null || !quantity.trim()}
              className="min-h-12 w-full rounded-xl bg-brand text-sm font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
            >
              {busy === "add" ? "جاري الإضافة…" : "حفظ في مخزون الأسرة"}
            </button>
          </form>
        )}
        {error && <Banner tone="danger">{error}</Banner>}
        {notice && <Banner tone="ok">{notice}</Banner>}
      </section>

      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 px-1">
          <h2 className="text-xl font-extrabold">مخزون الأسرة المتاح ({activeBatches.length})</h2>
          <div className="flex flex-wrap gap-1.5 text-xs">
            <button
              type="button"
              onClick={() => setStorageFilter("all")}
              className={`rounded-full border px-3.5 py-1.5 font-bold ${
                storageFilter === "all" ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
              }`}
            >
              الكل ({activeBatches.length})
            </button>
            {(["fridge", "freezer", "pantry"] as StorageLocation[]).map((loc) => {
              const count = activeBatches.filter((b) => b.storage_location === loc).length;
              return (
                <button
                  key={loc}
                  type="button"
                  onClick={() => setStorageFilter(loc)}
                  className={`rounded-full border px-3.5 py-1.5 font-bold ${
                    storageFilter === loc ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                  }`}
                >
                  {getStorageLabel(loc, lang)} ({count})
                </button>
              );
            })}
          </div>
        </div>

        {loadState === "loading" && (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="fw-card space-y-3 p-6">
              <div className="fw-skeleton h-5 w-1/2 rounded-lg" />
              <div className="fw-skeleton h-4 w-1/3 rounded-lg" />
              <div className="fw-skeleton h-10 w-full rounded-xl" />
            </div>
            <div className="fw-card space-y-3 p-6">
              <div className="fw-skeleton h-5 w-1/2 rounded-lg" />
              <div className="fw-skeleton h-4 w-1/3 rounded-lg" />
              <div className="fw-skeleton h-10 w-full rounded-xl" />
            </div>
          </div>
        )}
        {loadState === "error" && <Banner tone="danger">تعذر تحميل المخزون. حاول مرة أخرى.</Banner>}
        {loadState === "ready" && filteredActiveBatches.length === 0 && (
          <div className="fw-card p-8 text-center text-sm text-muted">
            <p>لا توجد مواد نشطة في هذا القسم حاليًا.</p>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {filteredActiveBatches.map((batch) => {
            const itemName = batch.ingredient_name_ar ?? ingredientNames[batch.ingredient_id] ?? "اسم المكوّن غير متاح";
            const gauge = freshnessBarPercent(batch);
            return (
              <article key={batch.id} className="fw-card-interactive flex flex-col justify-between space-y-4 p-5 sm:p-6">
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <span className="text-xs font-semibold text-muted">
                        {getStorageLabel(batch.storage_location, lang)}
                      </span>
                      <h3 className="text-lg font-extrabold text-ink">{itemName}</h3>
                      <p className="mt-0.5 text-sm font-bold text-brand">
                        {batch.canonical_qty} {UNIT_LABELS[batch.canonical_unit]}
                      </p>
                    </div>
                    <span
                      className={`shrink-0 rounded-full px-3 py-1 text-xs font-bold ${
                        batch.derived_expiry_status === "valid"
                          ? "bg-safe-soft text-safe"
                          : batch.derived_expiry_status === "expired"
                            ? "bg-danger-soft text-danger"
                            : "bg-brand-soft text-brand"
                      }`}
                    >
                      {getExpiryLabel(batch.derived_expiry_status, lang)}
                    </span>
                  </div>

                  <div className="space-y-1">
                    <div className="flex items-center justify-between text-xs text-muted">
                      <span>الصلاحية المطبوعة: {formatDate(batch.expires_at)}</span>
                      {batch.days_until_expiry !== null && batch.derived_expiry_status === "valid" && (
                        <span className="font-bold text-ink">
                          {batch.days_until_expiry === 0 ? "تنتهي اليوم" : `متبقي ${batch.days_until_expiry} يوم`}
                        </span>
                      )}
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                      <div className={`h-full rounded-full ${gauge.colorClass}`} style={{ width: `${gauge.pct}%` }} />
                    </div>
                  </div>

                  <div className="flex flex-wrap gap-2 pt-1">
                    {batch.is_opened ? (
                      <span className="rounded-xl bg-surface-subtle px-3 py-1.5 text-xs font-semibold text-muted">
                        عبوة مفتوحة
                      </span>
                    ) : (
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => markOpened(batch)}
                        className="rounded-xl border px-3 py-1.5 text-xs font-bold text-ink hover:bg-surface-subtle disabled:opacity-50"
                      >
                        {busy === `open-${batch.id}` ? "جاري التحديث..." : "تسجيل فتح العبوة"}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onCookWithIngredient(itemName)}
                      className="rounded-xl border border-brand/30 bg-brand-soft px-3 py-1.5 text-xs font-bold text-brand hover:bg-brand hover:text-white"
                    >
                      وصفات بهذا المكوّن
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        onAddShoppingNeeds([
                          {
                            name_ar: itemName,
                            quantity: "1",
                            unit_label: isEn ? "pack" : "عبوة",
                            note: isEn ? "Pantry restock" : "تعويض للمخزون المنزلي",
                            source: "pantry",
                          },
                        ]);
                        setNotice(isEn ? `Added "${itemName}" to Shopping List.` : `أُضيف «${itemName}» إلى قائمة مشترياتك.`);
                      }}
                      className="rounded-xl border px-3 py-1.5 text-xs font-bold text-ink hover:border-brand"
                    >
                      {isEn ? "Add to Shopping" : "أضف لمشترياتي"}
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void deleteBatch(batch)}
                      className="rounded-xl border border-danger/25 px-3 py-1.5 text-xs font-bold text-danger hover:bg-danger-soft disabled:opacity-50"
                    >
                      {busy === `delete-${batch.id}` ? "…" : isEn ? "Delete" : "حذف"}
                    </button>
                  </div>
                </div>

                <div className="space-y-3 border-t pt-3">
                  <details>
                    <summary className="cursor-pointer text-xs font-bold text-brand">تعديل الصلاحية أو مكان التخزين</summary>
                    <form onSubmit={(event) => updateBatch(event, batch)} className="mt-3 space-y-3 rounded-2xl bg-canvas p-3.5">
                      <div className="space-y-1">
                        <label htmlFor={`expiry-${batch.id}`} className="text-xs font-bold">تاريخ الصلاحية المطبوع</label>
                        <input
                          id={`expiry-${batch.id}`}
                          name="expires_at"
                          type="date"
                          defaultValue={batch.expires_at ?? ""}
                          className="min-h-10 w-full rounded-xl border bg-white px-3 text-sm"
                        />
                      </div>
                      <label className="flex items-start gap-2 text-xs text-muted">
                        <input
                          name="expiry-confirmed"
                          type="checkbox"
                          defaultChecked={batch.verification_status === "user_confirmed" && batch.expires_at !== null}
                          className="mt-0.5 accent-brand"
                        />
                        <span>تحققت من التاريخ المطبوع على العبوة</span>
                      </label>
                      <div className="space-y-1">
                        <label htmlFor={`storage-${batch.id}`} className="text-xs font-bold">مكان التخزين</label>
                        <select
                          id={`storage-${batch.id}`}
                          name="storage_location"
                          defaultValue={batch.storage_location}
                          className="min-h-10 w-full rounded-xl border bg-white px-3 text-sm"
                        >
                          {Object.entries(STORAGE_LABELS).map(([location, label]) => (
                            <option key={location} value={location}>{label}</option>
                          ))}
                        </select>
                      </div>
                      <button
                        type="submit"
                        disabled={busy !== null}
                        className="min-h-10 w-full rounded-xl border border-brand text-xs font-bold text-brand hover:bg-brand-soft disabled:opacity-50"
                      >
                        {busy === `update-${batch.id}` ? "جاري الحفظ…" : "حفظ التعديل"}
                      </button>
                    </form>
                  </details>

                  {batch.derived_expiry_status === "valid" && (
                    <form onSubmit={(event) => deductBatch(event, batch)} className="space-y-2 border-t pt-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <label htmlFor={`deduct-${batch.id}`} className="text-xs font-bold">
                          خصم استهلاك ({UNIT_LABELS[batch.canonical_unit]})
                        </label>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() => void executeDeduction(batch, batch.canonical_qty, "cooked")}
                          className="text-xs font-bold text-brand underline disabled:opacity-50"
                        >
                          استهلكت الكل ({batch.canonical_qty})
                        </button>
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_9.5rem_auto]">
                        <input
                          id={`deduct-${batch.id}`}
                          name="quantity"
                          type="number"
                          min="0.001"
                          max={batch.canonical_qty}
                          step="0.001"
                          required
                          placeholder="الكمية"
                          className="min-h-10 min-w-0 rounded-xl border bg-canvas/50 px-3 text-sm focus:bg-white"
                        />
                        <select name="event_type" aria-label="سبب الخصم" className="min-h-10 rounded-xl border bg-white px-2.5 text-xs font-semibold">
                          {DEDUCT_REASON_LABELS.map((reason) => (
                            <option key={reason.value} value={reason.value}>{reason.label}</option>
                          ))}
                        </select>
                        <button
                          type="submit"
                          disabled={busy !== null}
                          className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-50"
                        >
                          {busy === `deduct-${batch.id}` ? "…" : "تأكيد"}
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              </article>
            );
          })}
        </div>

        {emptyBatches.length > 0 && (
          <details className="fw-card p-4 text-sm">
            <summary className="cursor-pointer font-bold text-muted">
              {isEn ? `Finished packages (${emptyBatches.length})` : `عبوات مستهلكة بالكامل (${emptyBatches.length})`}
            </summary>
            <ul className="mt-3 space-y-2 text-xs text-muted">
              {emptyBatches.map((batch) => {
                const itemName = pickLocalized(
                  lang,
                  batch.ingredient_name_ar ?? ingredientNames[batch.ingredient_id],
                  batch.ingredient_name_en,
                ) || (isEn ? "Ingredient" : "مكوّن");
                return (
                  <li key={batch.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-canvas px-4 py-2.5">
                    <span>{itemName} (0 {getUnitLabel(batch.canonical_unit, lang)})</span>
                    <div className="flex items-center gap-3">
                      {onBuyInStore && (
                        <button
                          type="button"
                          onClick={() => onBuyInStore(itemName)}
                          className="font-bold text-safe hover:underline"
                        >
                          {t.shopInStore}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() =>
                          onAddShoppingNeeds([
                            { name_ar: itemName, quantity: "1", unit_label: isEn ? "pack" : "عبوة", source: "pantry" },
                          ])
                        }
                        className="font-bold text-brand hover:underline"
                      >
                        {isEn ? "+ Add to Shopping" : "+ أعد الشراء"}
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </details>
        )}
      </section>
    </div>
  );
}

type PortalPath = "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin";

function readPortalPath(): PortalPath {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/picker") return "/picker";
  if (path === "/dispatch") return "/dispatch";
  if (path === "/driver") return "/driver";
  if (path === "/pos") return "/pos";
  if (path === "/admin") return "/admin";
  return "/";
}

export default function App() {
  const [lang, setLang] = useState<Lang>(() => loadStoredLang());
  const t = COPY[lang];
  const warm = useBackendWarmup();
  const [portalPath, setPortalPath] = useState<PortalPath>(() => readPortalPath());
  const [stores, setStores] = useState<PublicStore[]>([]);
  const [storesState, setStoresState] = useState<"loading" | "ready" | "error">("loading");
  const [staffMemberships, setStaffMemberships] = useState<StaffMembership[]>([]);
  const [hasActiveAdmin, setHasActiveAdmin] = useState<boolean | null>(null);
  const [tab, setTab] = useState<Tab>("copilot");
  const navigatePortal = useCallback((nextPath: PortalPath) => {
    setPortalPath(nextPath);
    if (window.location.pathname !== nextPath) {
      window.history.pushState({}, "", nextPath);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);
  useEffect(() => {
    const onPopState = () => setPortalPath(readPortalPath());
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);
  const loadStoresAndBootstrap = useCallback(async () => {
    setStoresState("loading");
    try {
      const list = await api.stores();
      setStores(list);
      if (list[0]) {
        const st = await api.storeBootstrapStatus(list[0].id);
        setHasActiveAdmin(st.has_active_admin);
      }
      setStoresState("ready");
    } catch {
      setStoresState("error");
    }
  }, []);
  useEffect(() => {
    void loadStoresAndBootstrap();
  }, [loadStoresAndBootstrap]);
  // Watch server-driven client_app_version so Admin "Force Reload All Users" works cleanly
  const [reloadPendingMsg, setReloadPendingMsg] = useState<string | null>(null);
  useEffect(() => {
    const version = stores[0]?.client_app_version;
    if (!version || typeof window === "undefined") return;
    const key = "fw_client_app_version";
    const stored = Number(window.sessionStorage.getItem(key) || "0");
    if (!stored) {
      window.sessionStorage.setItem(key, String(version));
      return;
    }
    if (version > stored) {
      window.sessionStorage.setItem(key, String(version));
      setReloadPendingMsg(
        lang === "en"
          ? `A new update (v${version}) was pushed by the admin — reloading…`
          : `تم إطلاق تحديث جديد (v${version}) من الإدارة — جارٍ إعادة تشغيل التطبيق…`,
      );
      const timer = window.setTimeout(() => window.location.reload(), 1200);
      return () => window.clearTimeout(timer);
    }
  }, [stores, lang]);
  useEffect(() => {
    const check = () => {
      if (document.visibilityState === "visible") {
        void api
          .stores()
          .then((list) => {
            if (list.length > 0) setStores(list);
          })
          .catch(() => undefined);
      }
    };
    const interval = window.setInterval(check, 60_000);
    document.addEventListener("visibilitychange", check);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", check);
    };
  }, []);
  const [storeSeedQuery, setStoreSeedQuery] = useState<string | null>(null);
  const [storeInitialView, setStoreInitialView] = useState<StorefrontView | null>(null);
  const [cartDrawerOpen, setCartDrawerOpen] = useState(false);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [notifDrawerOpen, setNotifDrawerOpen] = useState(false);
  const [notifications, setNotifications] = useState<NotificationEntry[]>([]);
  const storeFlags = { ...DEFAULT_STORE_FEATURE_FLAGS, ...(stores[0]?.feature_flags || {}) };
  const storeFlagsRef = useRef(storeFlags);
  storeFlagsRef.current = storeFlags;
  useEffect(() => {
    installGlobalErrorReporting(() => storeFlagsRef.current.enable_client_error_logging);
  }, []);
  const [storeCartCount, setStoreCartCount] = useState(0);
  const [inventoryRefreshKey, setInventoryRefreshKey] = useState(0);
  const [autoSyncShoppingToPantry, setAutoSyncShoppingToPantry] = useState<boolean>(() => {
    try {
      const saved = window.localStorage.getItem("foodwise_autosync_shopping_pantry_v1");
      return saved === null ? true : saved === "true";
    } catch {
      return true;
    }
  });
  useEffect(() => {
    try {
      window.localStorage.setItem("foodwise_autosync_shopping_pantry_v1", String(autoSyncShoppingToPantry));
    } catch {
      /* ignore storage errors */
    }
  }, [autoSyncShoppingToPantry]);

  useEffect(() => {
    applyDocumentLang(lang);
    saveStoredLang(lang);
  }, [lang]);

  const [session, setSession] = useState<Session | null>(null);
  const token = session?.access_token ?? null;
  const loadNotifications = useCallback(async () => {
    if (!token) {
      setNotifications([]);
      return;
    }
    try {
      const list = await api.notifications(token);
      setNotifications(list);
    } catch {
      /* ignore transient polling failures */
    }
  }, [token]);
  useEffect(() => {
    void loadNotifications();
    if (!token) return;
    const id = window.setInterval(() => {
      void loadNotifications();
    }, 45000);
    return () => window.clearInterval(id);
  }, [loadNotifications, token]);
  const unreadNotifCount = notifications.filter((n) => !n.read_at).length;
  const [isPasswordRecovery, setIsPasswordRecovery] = useState(false);
  const [authBanner, setAuthBanner] = useState<AuthBannerState | null>(null);
  const [household, setHousehold] = useState<Household | null>(null);
  const [householdId, setHouseholdId] = useState<string | null>(null);
  const [householdName, setHouseholdName] = useState("");
  const [householdLoadState, setHouseholdLoadState] = useState<HouseholdLoadState>("idle");
  const [householdNameInput, setHouseholdNameInput] = useState("");
  const [householdSize, setHouseholdSize] = useState(1);
  const [memberProfiles, setMemberProfiles] = useState<HouseholdMemberProfile[]>([]);
  const [constraints, setConstraints] = useState<DietaryConstraint[]>([]);
  const [, setConstraintsLoadState] = useState<HouseholdLoadState>("idle");
  const [mealTargetScope, setMealTargetScope] = useState<TargetScope>("whole_household");
  const [selectedMealMemberIds, setSelectedMealMemberIds] = useState<string[]>([]);
  const [reactionState, setReactionState] = useState<LocalReactionState>(() => loadGuestReactions());
  const [reactionToast, setReactionToast] = useState<string | null>(null);
  const [barcodePrefill, setBarcodePrefill] = useState<BarcodeInventoryPrefill | null>(null);
  const [recipeSeedQuery, setRecipeSeedQuery] = useState<string | null>(null);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [profileNameInput, setProfileNameInput] = useState("");
  const [profilePhoneInput, setProfilePhoneInput] = useState("");
  const [profileBusy, setProfileBusy] = useState(false);
  const [shoppingItems, setShoppingItems] = useState<ShoppingNeedItem[]>(() => loadShoppingNeeds(null));
  const [guestDraftCount, setGuestDraftCount] = useState(0);
  const [setupBusy, setSetupBusy] = useState(false);
  const [setupFeedback, setSetupFeedback] = useState<{ tone: "danger" | "ok"; text: string } | null>(null);

  useEffect(() => {
    const loaded = loadShoppingNeeds(householdId);
    setShoppingItems(loaded);
    setGuestDraftCount(householdId ? loadShoppingNeeds(null).length : 0);
  }, [householdId]);

  const addShoppingNeeds = useCallback(
    (inputs: NewShoppingNeedInput[]) => {
      setShoppingItems((current) => {
        const next = [...current];
        for (const input of inputs) {
          const cleanName = input.name_ar.trim();
          if (!cleanName) continue;
          const duplicateIndex = next.findIndex(
            (existing) => !existing.checked && existing.name_ar.toLowerCase() === cleanName.toLowerCase(),
          );
          if (duplicateIndex >= 0) {
            const existing = next[duplicateIndex];
            const mergedNote = input.note && !existing.note.includes(input.note)
              ? [existing.note, input.note].filter(Boolean).join(" · ")
              : existing.note;
            next[duplicateIndex] = {
              ...existing,
              quantity: input.quantity?.trim() || existing.quantity,
              unit_label: input.unit_label?.trim() || existing.unit_label,
              note: mergedNote,
            };
          } else {
            next.unshift(buildShoppingNeedItem(input));
          }
        }
        saveShoppingNeeds(householdId, next);
        return next;
      });
    },
    [householdId],
  );

  const showReactionToast = useCallback((text: string) => {
    setReactionToast(text);
    window.setTimeout(() => {
      setReactionToast((cur) => (cur === text ? null : cur));
    }, 3200);
  }, []);

  const syncShoppingItemToPantry = useCallback(
    async (item: ShoppingNeedItem) => {
      if (!token || !householdId || item.synced_to_pantry) return;
      const converted = mapShoppingUnitToCanonical(item.unit_label, item.quantity);
      if (!converted) {
        showReactionToast(
          lang === "en"
            ? `Open Pantry to confirm unit for "${item.name_ar}".`
            : `افتح «مخزوني» لتحديد وحدة «${item.name_ar}» يدويًا.`,
        );
        return;
      }

      try {
        let candidates = await api.ingredients(item.name_ar, 5);
        if (candidates.length === 0) {
          const firstWord = item.name_ar.trim().split(/\s+/)[0];
          if (firstWord && firstWord !== item.name_ar.trim()) {
            candidates = await api.ingredients(firstWord, 5);
          }
        }
        const match = candidates[0];
        if (!match) {
          showReactionToast(
            lang === "en"
              ? `No exact ingredient match for "${item.name_ar}". Move manually in Pantry.`
              : `لم أجد مطابقة دقيقة لـ «${item.name_ar}»؛ انقله من زر «نقل لمخزوني».`,
          );
          return;
        }
        if (match.canonical_unit !== converted.unit && match.canonical_unit !== "pcs") {
          showReactionToast(
            lang === "en"
              ? `Unit mismatch for "${item.name_ar}" (${match.canonical_unit}). Confirm manually in Pantry.`
              : `وحدة «${item.name_ar}» مختلفة عن المخزون (${getUnitLabel(match.canonical_unit, lang)}). أكّدها يدويًا.`,
          );
          return;
        }

        const finalUnit = match.canonical_unit;
        const finalQty = finalUnit === "pcs" && converted.unit !== "pcs" ? "1.000" : converted.qty;
        await api.addInventoryBatch(
          householdId,
          {
            ingredient_id: match.id,
            quantity: finalQty,
            unit: finalUnit,
            purchased_at: todayCairoIso(),
            expires_at: null,
            storage_location: match.default_storage,
            identity_confidence: "manual",
            verification_status: "unverified",
            source: "manual",
          },
          token,
        );
        setShoppingItems((current) => {
          const next = current.map((entry) =>
            entry.id === item.id ? { ...entry, synced_to_pantry: true } : entry,
          );
          saveShoppingNeeds(householdId, next);
          return next;
        });
        setInventoryRefreshKey((k) => k + 1);
        showReactionToast(
          lang === "en"
            ? `Added "${pickLocalized(lang, match.name_ar, match.name_en)}" to your Pantry automatically.`
            : `تمت إضافة «${match.name_ar}» لمخزونك تلقائيًا.`,
        );
      } catch {
        showReactionToast(
          lang === "en"
            ? `Could not auto-add "${item.name_ar}" to Pantry right now.`
            : `تعذر إضافة «${item.name_ar}» للمخزون تلقائيًا الآن.`,
        );
      }
    },
    [householdId, lang, showReactionToast, token],
  );

  const toggleShoppingChecked = useCallback(
    (id: string) => {
      let newlyBought: ShoppingNeedItem | null = null;
      setShoppingItems((current) => {
        const next = current.map((item) => {
          if (item.id !== id) return item;
          const nextChecked = !item.checked;
          if (nextChecked && !item.synced_to_pantry) {
            newlyBought = { ...item, checked: true };
          }
          return { ...item, checked: nextChecked };
        });
        saveShoppingNeeds(householdId, next);
        return next;
      });
      if (newlyBought && autoSyncShoppingToPantry && token && householdId) {
        void syncShoppingItemToPantry(newlyBought);
      }
    },
    [autoSyncShoppingToPantry, householdId, syncShoppingItemToPantry, token],
  );

  const handleOrderPlaced = useCallback(
    (orderedNames: string[]) => {
      const normalized = orderedNames.map((n) => n.trim().toLowerCase()).filter(Boolean);
      if (normalized.length === 0) return;
      setShoppingItems((current) => {
        let changed = false;
        const next = current.map((item) => {
          if (item.checked) return item;
          const key = item.name_ar.trim().toLowerCase();
          const matched = normalized.some((name) => name.includes(key) || key.includes(name));
          if (!matched) return item;
          changed = true;
          return { ...item, checked: true };
        });
        if (changed) saveShoppingNeeds(householdId, next);
        return changed ? next : current;
      });
      showReactionToast(
        lang === "en"
          ? "Order confirmed! Matching items updated in your Shopping List."
          : "تم تأكيد طلبك وتحديث الأصناف المطابقة في قائمة مشترياتك.",
      );
    },
    [householdId, lang, showReactionToast],
  );

  const removeShoppingItem = useCallback(
    (id: string) => {
      setShoppingItems((current) => {
        const next = current.filter((item) => item.id !== id);
        saveShoppingNeeds(householdId, next);
        return next;
      });
    },
    [householdId],
  );

  const clearCheckedShoppingItems = useCallback(() => {
    setShoppingItems((current) => {
      const next = current.filter((item) => !item.checked);
      saveShoppingNeeds(householdId, next);
      return next;
    });
  }, [householdId]);

  const mergeGuestShoppingDraft = useCallback(() => {
    if (!householdId) return;
    const guestItems = loadShoppingNeeds(null);
    if (guestItems.length === 0) return;
    addShoppingNeeds(guestItems);
    saveShoppingNeeds(null, []);
    setGuestDraftCount(0);
  }, [householdId, addShoppingNeeds]);

  useEffect(() => {
    if (!supabase) return;

    const searchParams = new URLSearchParams(window.location.search);
    const rawHash = window.location.hash.startsWith("#") ? window.location.hash.slice(1) : window.location.hash;
    const hashParams = new URLSearchParams(rawHash);
    const urlError = hashParams.get("error") ?? searchParams.get("error");
    const urlErrorCode = hashParams.get("error_code") ?? searchParams.get("error_code");
    const urlAuthType = hashParams.get("type") ?? searchParams.get("type");
    const hasAuthCallback = Boolean(
      urlAuthType || hashParams.get("access_token") || searchParams.get("code"),
    );

    const clearUrl = () => {
      if (window.location.search || window.location.hash) {
        window.history.replaceState({}, "", window.location.pathname);
      }
    };

    if (urlError || urlErrorCode) {
      setTab("account");
      setAuthBanner({
        tone: "danger",
        text: "رابط التأكيد أو الاستعادة غير صالح أو استُخدم مسبقًا. إذا أكّدت بريدك سابقًا جرّب تسجيل الدخول مباشرة، أو اطلب رابطًا جديدًا.",
      });
      clearUrl();
    } else if (urlAuthType === "recovery") {
      setIsPasswordRecovery(true);
      setTab("account");
    }

    supabase.auth.getSession().then(({ data }) => {
      setSession(data.session);
      if (data.session && hasAuthCallback && !urlError && !urlErrorCode) {
        if (urlAuthType === "signup" || urlAuthType === "email") {
          setTab("account");
          setAuthBanner({ tone: "ok", text: "تم تأكيد بريدك الإلكتروني وتسجيل دخولك بنجاح." });
        }
        clearUrl();
      }
    });

    const { data } = supabase.auth.onAuthStateChange((event, nextSession) => {
      setSession(nextSession);
      if (event === "PASSWORD_RECOVERY") {
        setIsPasswordRecovery(true);
        setTab("account");
        setAuthBanner({ tone: "warn", text: "أدخل كلمة مرور جديدة لحسابك الآن." });
        clearUrl();
      } else if (event === "SIGNED_IN" && hasAuthCallback && urlAuthType !== "recovery") {
        if (urlAuthType === "signup" || urlAuthType === "email") {
          setTab("account");
          setAuthBanner({ tone: "ok", text: "تم تأكيد بريدك الإلكتروني وتسجيل دخولك بنجاح." });
        }
        clearUrl();
      }
    });
    return () => data.subscription.unsubscribe();
  }, []);

  useEffect(() => {
    let cancelled = false;
    if (!token) {
      setProfile(null);
      setHousehold(null);
      setHouseholdId(null);
      setHouseholdName("");
      setHouseholdLoadState("idle");
      setMemberProfiles([]);
      setConstraints([]);
      setConstraintsLoadState("idle");
      setMealTargetScope("whole_household");
      setSelectedMealMemberIds([]);
      setReactionState(loadGuestReactions());
      setStaffMemberships([]);
      return;
    }

    api
      .myStaffMemberships(token)
      .then((list) => {
        if (!cancelled) setStaffMemberships(list);
      })
      .catch(() => {
        if (!cancelled) setStaffMemberships([]);
      });

    api
      .profile(token)
      .then((userProfile) => {
        if (cancelled) return;
        setProfile(userProfile);
        setProfileNameInput(userProfile.full_name ?? "");
        setProfilePhoneInput(userProfile.phone ?? "");
        if (userProfile.preferred_lang === "en" || userProfile.preferred_lang === "ar") {
          setLang(userProfile.preferred_lang);
        }
      })
      .catch(() => undefined);

    setHousehold(null);
    setHouseholdId(null);
    setHouseholdName("");
    setMemberProfiles([]);
    setConstraints([]);
    setConstraintsLoadState("idle");
    setSetupFeedback(null);
    setHouseholdLoadState("loading");
    api
      .households(token)
      .then((households) => {
        if (cancelled) return;
        const first = households[0] ?? null;
        setHousehold(first);
        setHouseholdId(first?.id ?? null);
        setHouseholdName(first?.name ?? "");
        setHouseholdLoadState("ready");
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setHousehold(null);
        setHouseholdId(null);
        setHouseholdName("");
        if (error instanceof ApiError && error.status === 401) {
          void supabase?.auth.signOut({ scope: "local" });
          setSession(null);
          setHouseholdLoadState("idle");
          setAuthBanner({
            tone: "warn",
            text: "انتهت صلاحية جلستك. سجّل الدخول مرة أخرى للمتابعة.",
          });
          return;
        }
        setHouseholdLoadState("error");
      });

    return () => {
      cancelled = true;
    };
  }, [token]);

  useEffect(() => {
    let cancelled = false;
    if (!token || !householdId) {
      setConstraints([]);
      setMemberProfiles([]);
      setConstraintsLoadState("idle");
      return;
    }

    setConstraintsLoadState("loading");
    Promise.all([
      api.dietaryConstraints(householdId, token),
      api.memberProfiles(householdId, token, true).catch(() => [] as HouseholdMemberProfile[]),
      api.recipeInteractionSummary(householdId, token).catch(() => null),
    ])
      .then(([items, profiles, summary]) => {
        if (cancelled) return;
        setConstraints(items);
        setMemberProfiles(profiles);
        if (summary) {
          setReactionState({
            savedIds: summary.saved_recipe_ids,
            dislikedIds: summary.disliked_recipe_ids,
            cookedIds: summary.cooked_recipe_ids,
            cookedThisWeek: summary.cooked_this_week_count,
          });
        }
        setConstraintsLoadState("ready");
      })
      .catch(() => {
        if (cancelled) return;
        setConstraintsLoadState("error");
      });

    return () => {
      cancelled = true;
    };
  }, [householdId, token]);

  const createHousehold = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !householdNameInput.trim()) return;

    setSetupBusy(true);
    setSetupFeedback(null);
    try {
      const created = await api.createHousehold(
        { name: householdNameInput.trim(), household_size: householdSize },
        token,
      );
      setHousehold(created);
      setHouseholdId(created.id);
      setHouseholdName(created.name);
      setHouseholdNameInput("");
      setHouseholdLoadState("ready");
      setSetupFeedback({ tone: "ok", text: "تم إنشاء الأسرة. أضف أفرادها وقيود الحساسية الآن." });
    } catch (error) {
      setSetupFeedback({ tone: "danger", text: householdErrorMessage(error) });
    } finally {
      setSetupBusy(false);
    }
  };

  const handleToggleSaveRecipe = useCallback(
    (recipeId: string) => {
      const alreadySaved = reactionState.savedIds.includes(recipeId);
      const nextSaved = alreadySaved
        ? reactionState.savedIds.filter((id) => id !== recipeId)
        : [...reactionState.savedIds, recipeId];
      const nextState = { ...reactionState, savedIds: nextSaved };
      setReactionState(nextState);
      if (token && householdId) {
        void api
          .logRecipeInteraction(
            householdId,
            {
              recipe_id: recipeId,
              event_type: "save",
              context_json: alreadySaved ? { removed: true } : {},
            },
            token,
          )
          .catch(() => undefined);
      } else {
        saveGuestReactions(nextState);
      }
      showReactionToast(alreadySaved ? "تمت إزالة الوصفة من المفضلة." : "تم حفظ الوصفة في مفضلات الأسرة.");
    },
    [householdId, reactionState, showReactionToast, token],
  );

  const handleMarkRecipeCooked = useCallback(
    (recipe: RecipeHit) => {
      const nextCooked = reactionState.cookedIds.includes(recipe.recipe_id)
        ? reactionState.cookedIds
        : [...reactionState.cookedIds, recipe.recipe_id];
      const nextState = {
        ...reactionState,
        cookedIds: nextCooked,
        cookedThisWeek: reactionState.cookedThisWeek + 1,
      };
      setReactionState(nextState);
      if (token && householdId) {
        void api
          .logRecipeInteraction(
            householdId,
            { recipe_id: recipe.recipe_id, event_type: "cook" },
            token,
          )
          .catch(() => undefined);
      } else {
        saveGuestReactions(nextState);
      }
      showReactionToast(`بالهنا والشفا! سُجلت «${recipe.title_ar}» كوجبة مطبوخة اليوم.`);
    },
    [householdId, reactionState, showReactionToast, token],
  );

  const handleToggleDislikeRecipe = useCallback(
    (recipe: RecipeHit) => {
      const nextDisliked = reactionState.dislikedIds.includes(recipe.recipe_id)
        ? reactionState.dislikedIds
        : [...reactionState.dislikedIds, recipe.recipe_id];
      const nextState = { ...reactionState, dislikedIds: nextDisliked };
      setReactionState(nextState);
      if (token && householdId) {
        void api
          .logRecipeInteraction(
            householdId,
            { recipe_id: recipe.recipe_id, event_type: "dislike" },
            token,
          )
          .catch(() => undefined);
      } else {
        saveGuestReactions(nextState);
      }
    },
    [householdId, reactionState, token],
  );

  const handleUndoDislikeRecipe = useCallback(
    (recipeId: string) => {
      const nextState = {
        ...reactionState,
        dislikedIds: reactionState.dislikedIds.filter((id) => id !== recipeId),
      };
      setReactionState(nextState);
      if (token && householdId) {
        void api
          .logRecipeInteraction(
            householdId,
            { recipe_id: recipeId, event_type: "dislike", context_json: { removed: true } },
            token,
          )
          .catch(() => undefined);
      } else {
        saveGuestReactions(nextState);
      }
    },
    [householdId, reactionState, token],
  );

  const handleToggleMealMember = useCallback((memberId: string) => {
    setMealTargetScope("selected_members");
    setSelectedMealMemberIds((prev) => {
      const next = prev.includes(memberId) ? prev.filter((id) => id !== memberId) : [...prev, memberId];
      if (next.length === 0) {
        setMealTargetScope("whole_household");
        return [];
      }
      return next;
    });
  }, []);

  const saveProfileDetails = async (event: FormEvent) => {
    event.preventDefault();
    if (!token) return;
    setProfileBusy(true);
    setSetupFeedback(null);
    try {
      const updated = await api.updateProfile(
        {
          full_name: profileNameInput.trim() || null,
          phone: profilePhoneInput.trim() || null,
        },
        token,
      );
      setProfile(updated);
      setSetupFeedback({ tone: "ok", text: "تم حفظ بياناتك الشخصية." });
    } catch {
      setSetupFeedback({ tone: "danger", text: "تعذر تحديث بيانات البروفايل الآن." });
    } finally {
      setProfileBusy(false);
    }
  };

  const pendingShoppingCount = shoppingItems.filter((item) => !item.checked).length;
  const activeMemberProfiles = memberProfiles.filter((m) => m.status === "active");
  const activeAllergens = Array.from(
    new Set(
      constraints
        .filter((c): c is DietaryConstraint & { allergen_code: AllergenCode } => {
          if (c.constraint_type !== "allergen" || c.allergen_code === null) return false;
          if (!c.member_profile_id) return true;
          return activeMemberProfiles.some((m) => m.id === c.member_profile_id);
        })
        .map((c) => getAllergenLabel(c.allergen_code, lang)),
    ),
  );
  const localizedAllergenLabels = ALLERGEN_LABELS_BY_LANG[lang];
  const hasVerifiedConstraints = activeAllergens.length > 0;
  const savedRecipeSet = new Set(reactionState.savedIds);
  const dislikedRecipeSet = new Set(reactionState.dislikedIds);
  const cookedRecipeSet = new Set(reactionState.cookedIds);
  const mealScopeBarNode =
    token && householdId && activeMemberProfiles.length > 0 ? (
      <MealScopeBar
        lang={lang}
        activeMembers={activeMemberProfiles}
        constraints={constraints}
        allergenLabels={localizedAllergenLabels}
        targetScope={mealTargetScope}
        selectedMemberIds={selectedMealMemberIds}
        onSelectWhole={() => {
          setMealTargetScope("whole_household");
          setSelectedMealMemberIds([]);
        }}
        onToggleMember={handleToggleMealMember}
        onOpenFamily={() => setTab("account")}
      />
    ) : null;
  const firstName = profile?.full_name?.trim().split(/\s+/)[0] || null;

  const toggleLang = useCallback(() => {
    const nextLang: Lang = lang === "ar" ? "en" : "ar";
    setLang(nextLang);
    if (token) {
      void api.updateProfile({ preferred_lang: nextLang }, token).catch(() => undefined);
    }
  }, [lang, token]);

  if (portalPath === "/picker") {
    return (
      <Suspense fallback={portalLoadingFallback}>
        <PickerPortal
          lang={lang}
          token={token}
          stores={stores}
          storesState={storesState}
          backendState={warm}
          memberships={staffMemberships}
          hasActiveAdmin={hasActiveAdmin}
          onRetryConnection={() => void loadStoresAndBootstrap()}
          onToggleLang={toggleLang}
          onNavigate={navigatePortal}
          onOpenAccount={() => {
            navigatePortal("/");
            setTab("account");
          }}
        />
      </Suspense>
    );
  }

  if (portalPath === "/dispatch") {
    return (
      <Suspense fallback={portalLoadingFallback}>
        <DispatchPortal
          lang={lang}
          token={token}
          stores={stores}
          storesState={storesState}
          backendState={warm}
          memberships={staffMemberships}
          onRetryConnection={() => void loadStoresAndBootstrap()}
          onToggleLang={toggleLang}
          onNavigate={navigatePortal}
          onOpenAccount={() => {
            navigatePortal("/");
            setTab("account");
          }}
        />
      </Suspense>
    );
  }

  if (portalPath === "/driver") {
    return (
      <Suspense fallback={portalLoadingFallback}>
        <DriverPortal
          lang={lang}
          token={token}
          memberships={staffMemberships}
          onToggleLang={toggleLang}
          onNavigate={navigatePortal}
          onOpenAccount={() => {
            navigatePortal("/");
            setTab("account");
          }}
        />
      </Suspense>
    );
  }

  if (portalPath === "/pos") {
    return (
      <Suspense fallback={portalLoadingFallback}>
        <PosPortal
          lang={lang}
          token={token}
          stores={stores}
          memberships={staffMemberships}
          onToggleLang={toggleLang}
          onNavigate={navigatePortal}
          onOpenAccount={() => {
            navigatePortal("/");
            setTab("account");
          }}
        />
      </Suspense>
    );
  }

  if (portalPath === "/admin") {
    return (
      <Suspense fallback={portalLoadingFallback}>
        <AdminPortal
          lang={lang}
          token={token}
          stores={stores}
          storesState={storesState}
          backendState={warm}
          memberships={staffMemberships}
          hasActiveAdmin={hasActiveAdmin}
          onRetryConnection={() => void loadStoresAndBootstrap()}
          onBootstrapCompleted={(membership) => {
            setStaffMemberships((prev) => [...prev.filter((m) => m.id !== membership.id), membership]);
            setHasActiveAdmin(true);
          }}
          onToggleLang={toggleLang}
          onNavigate={navigatePortal}
          onOpenAccount={() => {
            navigatePortal("/");
            setTab("account");
          }}
        />
      </Suspense>
    );
  }

  const navItems: { key: Tab; icon: React.ReactNode; label: string; badge?: number }[] = [
    ...(storeFlags.enable_ai_copilot
      ? [{ key: "copilot" as Tab, icon: <SparklessChatIcon className="h-4.5 w-4.5" />, label: t.navCopilot }]
      : []),
    ...(storeFlags.enable_meal_planner
      ? [{ key: "plan" as Tab, icon: <ChefHatIcon className="h-4.5 w-4.5" />, label: t.navPlan }]
      : []),
    { key: "search", icon: <BookOpenIcon className="h-4.5 w-4.5" />, label: t.navRecipes },
    { key: "store", icon: <StoreIcon className="h-4.5 w-4.5" />, label: t.navStore, badge: storeCartCount },
    { key: "shopping", icon: <ShoppingBagIcon className="h-4.5 w-4.5" />, label: t.navShopping, badge: pendingShoppingCount },
    { key: "inventory", icon: <ArchiveBoxIcon className="h-4.5 w-4.5" />, label: t.navInventory },
    { key: "barcode", icon: <BarcodeScanIcon className="h-4.5 w-4.5" />, label: t.navBarcode },
  ];

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-6xl flex-col space-y-5 px-4 pt-4 pb-28 sm:px-6 sm:pt-6 md:px-8 md:pb-12">
      <header className="relative overflow-hidden rounded-3xl bg-gradient-to-l from-[#F96302] via-[#EF5B00] to-[#D94E00] p-5 text-white shadow-md sm:p-6">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-12 -left-12 h-44 w-44 rounded-full bg-white/14 blur-2xl"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -right-10 -bottom-14 h-40 w-40 rounded-full bg-[#FFB87A]/25 blur-2xl"
        />
        <div className="relative z-10 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-4">
            <img
              src="/foodwise-logo.png"
              alt="FoodWise"
              className="h-12 w-auto max-w-[180px] rounded-2xl bg-white px-3 py-1.5 object-contain shadow-xs sm:h-14"
            />
            <div className="space-y-0.5">
              <p className="text-sm font-extrabold text-white sm:text-base">{t.brandSubtitle}</p>
              <p className="text-xs font-medium text-white/90 sm:text-sm">
                {t.brandTagline}
              </p>
            </div>
          </div>
          <div className="flex w-full items-center gap-2 sm:w-auto">
            {token && (
              <button
                type="button"
                onClick={() => {
                  setNotifDrawerOpen(true);
                  void loadNotifications();
                }}
                aria-label={lang === "ar" ? "الإشعارات" : "Notifications"}
                className="relative inline-flex min-h-11 shrink-0 items-center justify-center gap-1 rounded-2xl border border-white/40 bg-white/15 px-3 text-sm font-extrabold text-white backdrop-blur-xs hover:bg-white/25"
              >
                <span aria-hidden="true">🔔</span>
                {unreadNotifCount > 0 && (
                  <span className="rounded-full bg-white px-1.5 py-0.5 text-[10px] font-extrabold text-brand">
                    {unreadNotifCount}
                  </span>
                )}
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setTab("store");
                setCartDrawerOpen(true);
              }}
              aria-label={t.viewCart}
              className="relative inline-flex min-h-11 shrink-0 items-center justify-center gap-1.5 rounded-2xl border border-white/40 bg-white/15 px-3.5 text-xs font-extrabold text-white backdrop-blur-xs hover:bg-white/25"
            >
              <ShoppingBagIcon className="h-4.5 w-4.5" />
              {storeCartCount > 0 && (
                <span className="rounded-full bg-white px-1.5 py-0.5 text-[10px] font-extrabold text-brand">
                  {storeCartCount}
                </span>
              )}
            </button>
            <button
              type="button"
              onClick={toggleLang}
              aria-label={lang === "ar" ? "Switch to English" : "التبديل للعربية"}
              className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-2xl border border-white/40 bg-white/15 px-4 text-xs font-extrabold text-white backdrop-blur-xs hover:bg-white/25"
            >
              {lang === "ar" ? "EN" : "AR"}
            </button>
            <button
              type="button"
              onClick={() => setTab("account")}
              className={`inline-flex min-h-11 flex-1 shrink-0 items-center justify-center gap-2 rounded-2xl px-5 text-sm font-bold shadow-xs sm:flex-none ${
                tab === "account"
                  ? "bg-ink text-white"
                  : "bg-white text-brand hover:bg-brand-soft"
              }`}
            >
              <UserIcon className="h-4 w-4" />
              <span>{session ? (firstName ? firstName : t.accountBtn) : t.loginBtn}</span>
            </button>
          </div>
        </div>
      </header>

      <nav
        aria-label={lang === "ar" ? "التنقل الرئيسي" : "Main navigation"}
        className="fixed inset-x-0 bottom-0 z-30 mx-auto flex w-full max-w-2xl overflow-x-auto border-t bg-white/95 px-1.5 py-1.5 pb-[calc(0.375rem+env(safe-area-inset-bottom))] shadow-[0_-8px_28px_rgba(24,34,48,0.08)] backdrop-blur md:sticky md:top-3 md:max-w-5xl md:rounded-2xl md:border md:p-1.5 md:shadow-sm"
      >
        {navItems.map((item) => {
          const active = tab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              aria-current={active ? "page" : undefined}
              onClick={() => setTab(item.key)}
              className={`relative flex min-h-11 flex-1 flex-col items-center justify-center gap-0.5 rounded-xl px-1.5 text-[11px] font-bold md:flex-row md:gap-2 md:px-3 md:text-sm ${
                active ? "bg-brand text-white shadow-xs" : "text-muted hover:bg-brand-soft/60 hover:text-brand"
              }`}
            >
              {item.icon}
              <span>{item.label}</span>
              {item.badge !== undefined && item.badge > 0 && (
                <span
                  className={`rounded-full px-1.5 py-0.2 text-[10px] font-extrabold ${
                    active ? "bg-white text-brand" : "bg-brand text-white"
                  }`}
                >
                  {item.badge}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {staffMemberships.length > 0 && (() => {
        const staffPortals = getAllowedPortals(staffMemberships);
        return (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-ink/15 bg-white px-4 py-2 text-xs shadow-xs">
            <span className="font-bold text-ink">
              {lang === "en" ? "Store Staff Access" : "بوابات فريق المتجر"}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {staffPortals.picker && (
                <button
                  type="button"
                  onClick={() => navigatePortal("/picker")}
                  className="min-h-8 rounded-lg bg-safe-soft px-3 font-bold text-safe hover:bg-safe hover:text-white"
                >
                  Picker
                </button>
              )}
              {staffPortals.dispatch && (
                <button
                  type="button"
                  onClick={() => navigatePortal("/dispatch")}
                  className="min-h-8 rounded-lg bg-canvas px-3 font-bold text-ink hover:bg-ink hover:text-white"
                >
                  Dispatch
                </button>
              )}
              {staffPortals.driver && (
                <button
                  type="button"
                  onClick={() => navigatePortal("/driver")}
                  className="min-h-8 rounded-lg bg-canvas px-3 font-bold text-ink hover:bg-ink hover:text-white"
                >
                  Driver & OTP
                </button>
              )}
              {staffPortals.pos && (
                <button
                  type="button"
                  onClick={() => navigatePortal("/pos")}
                  className="min-h-8 rounded-lg bg-brand-soft px-3 font-bold text-brand hover:bg-brand hover:text-white"
                >
                  POS
                </button>
              )}
              {staffPortals.admin && (
                <button
                  type="button"
                  onClick={() => navigatePortal("/admin")}
                  className="min-h-8 rounded-lg bg-brand-soft px-3 font-bold text-brand hover:bg-brand hover:text-white"
                >
                  BI&Admin
                </button>
              )}
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="min-h-8 rounded-lg border border-ink/20 bg-white px-2.5 font-bold text-ink hover:bg-canvas"
                title={lang === "en" ? "Reload App" : "إعادة تشغيل / تحديث التطبيق"}
              >
                {lang === "en" ? "↻ Reload" : "↻ تحديث"}
              </button>
            </div>
          </div>
        );
      })()}

      {reloadPendingMsg && <Banner tone="warn">{reloadPendingMsg}</Banner>}
      {stores[0]?.maintenance_mode && (
        <Banner tone="danger">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {(lang === "en"
                ? stores[0].maintenance_message_en || stores[0].maintenance_message_ar
                : stores[0].maintenance_message_ar || stores[0].maintenance_message_en) ||
                (lang === "en"
                  ? "The store is briefly under maintenance. Please refresh in a moment."
                  : "المتجر في صيانة مؤقتة حاليًا. يُرجى إعادة المحاولة بعد لحظات.")}
            </span>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-lg bg-white px-3 py-1 text-xs font-extrabold text-danger shadow-xs"
            >
              {lang === "en" ? "Reload App" : "إعادة تحميل التطبيق"}
            </button>
          </div>
        </Banner>
      )}

      {warm === "warming" && <Banner tone="warn">{t.serverWarming}</Banner>}
      {warm === "down" && <Banner tone="danger">{t.serverDown}</Banner>}
      {token && householdLoadState === "loading" && <Banner tone="warn">{t.householdLoading}</Banner>}
      {token && householdLoadState === "error" && <Banner tone="danger">{t.householdError}</Banner>}

      {tab !== "account" && token && householdLoadState === "ready" && (
        <div
          className={`mx-auto flex w-full max-w-4xl flex-wrap items-center justify-between gap-3 rounded-2xl border px-4 py-2.5 text-xs shadow-xs sm:text-sm ${
            householdId && hasVerifiedConstraints
              ? "border-safe/25 bg-safe-soft/75"
              : "border-brand/25 bg-brand-soft/70"
          }`}
        >
          {!householdId ? (
            <>
              <span className="font-medium text-ink">{t.setupHouseholdPrompt}</span>
              <button type="button" onClick={() => setTab("account")} className="font-bold text-brand hover:underline">
                {t.setupHouseholdCta}
              </button>
            </>
          ) : hasVerifiedConstraints ? (
            <>
              <span className="inline-flex items-center gap-1.5 font-bold text-safe">
                <ShieldCheckIcon className="h-4 w-4 shrink-0" />
                <span>
                  {t.householdProtectedPrefix} {householdName || (lang === "en" ? "Home" : "البيت")} · {t.allergensProtected} {activeAllergens.join(lang === "en" ? ", " : "، ")}
                </span>
              </span>
              <button type="button" onClick={() => setTab("account")} className="font-bold text-safe hover:underline">
                {t.edit}
              </button>
            </>
          ) : (
            <>
              <span className="font-medium text-ink">
                {t.householdProtectedPrefix} {householdName || (lang === "en" ? "Home" : "البيت")} · {t.noAllergensSaved}
              </span>
              <button type="button" onClick={() => setTab("account")} className="font-bold text-brand hover:underline">
                {t.addAllergen}
              </button>
            </>
          )}
        </div>
      )}

      <main className="flex-1">
        {tab === "account" && (
          <div className="fw-enter space-y-6">
            <AuthBox
              lang={lang}
              session={session}
              isPasswordRecovery={isPasswordRecovery}
              authBanner={authBanner}
              onClearAuthBanner={() => setAuthBanner(null)}
              onRecoveryComplete={(message) => {
                setIsPasswordRecovery(false);
                setAuthBanner({ tone: "ok", text: message });
              }}
            />

            {token && (staffMemberships.length > 0 || hasActiveAdmin === false) && (
              <section className="fw-card mx-auto flex w-full max-w-2xl flex-wrap items-center justify-between gap-3 border-brand/25 p-5 sm:px-8">
                <div className="flex items-center gap-3">
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-ink text-white">
                    <ShieldCheckIcon className="h-5 w-5" />
                  </div>
                  <div>
                    <h2 className="text-base font-extrabold text-ink">
                      {lang === "en" ? "Store Operations & Admin BI" : "إدارة المتجر والتشغيل"}
                    </h2>
                    <p className="text-xs text-muted">
                      {hasActiveAdmin === false
                        ? lang === "en"
                          ? "Activate founding Store Admin access to manage pricing, staff, and P&L."
                          : "فعّل صلاحية مدير المتجر المؤسس لإدارة الأسعار والطلبات والأرباح."
                        : lang === "en"
                          ? "Open the Picker fulfillment queue or Admin BI dashboard."
                          : "انتقل لبوابة التحضير أو لوحة الأرباح والموظفين."}
                    </p>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => navigatePortal("/picker")}
                    className="min-h-10 rounded-xl border border-safe/35 bg-safe-soft px-4 text-xs font-bold text-safe hover:bg-safe hover:text-white"
                  >
                    {lang === "en" ? "Picker" : "التحضير"}
                  </button>
                  <button
                    type="button"
                    onClick={() => navigatePortal("/dispatch")}
                    className="min-h-10 rounded-xl border bg-white px-4 text-xs font-bold text-ink hover:bg-canvas"
                  >
                    {lang === "en" ? "Dispatch" : "التوزيع"}
                  </button>
                  <button
                    type="button"
                    onClick={() => navigatePortal("/driver")}
                    className="min-h-10 rounded-xl border bg-white px-4 text-xs font-bold text-ink hover:bg-canvas"
                  >
                    {lang === "en" ? "Driver" : "المندوب"}
                  </button>
                  <button
                    type="button"
                    onClick={() => navigatePortal("/admin")}
                    className="min-h-10 rounded-xl bg-ink px-4 text-xs font-bold text-white hover:opacity-90"
                  >
                    {lang === "en" ? "Admin BI" : "لوحة الإدارة"}
                  </button>
                </div>
              </section>
            )}

            {token && householdId && (
              <section className="fw-card mx-auto flex w-full max-w-2xl flex-wrap items-center justify-between gap-3 p-5 sm:px-8">
                <div className="flex items-center gap-3">
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
                    <ShoppingBagIcon className="h-5 w-5" />
                  </div>
                  <div>
                    <h2 className="text-base font-extrabold text-ink">{t.myOrders}</h2>
                    <p className="text-xs text-muted">
                      {lang === "en" ? "Track orders and add received items to your Pantry." : "تابع طلباتك وأضف المشتريات المستلمة إلى مخزونك."}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setStoreInitialView("orders");
                    setTab("store");
                  }}
                  className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
                >
                  {lang === "en" ? "Open My Orders" : "عرض طلباتي"}
                </button>
              </section>
            )}

            {token && profile && (
              <section className="fw-card mx-auto w-full max-w-2xl space-y-4 p-6 sm:p-8">
                <div className="space-y-1">
                  <h2 className="text-xl font-extrabold">{lang === "en" ? "Personal Details" : "بياناتك الشخصية"}</h2>
                  <p className="text-sm text-muted">
                    {lang === "en" ? "Update your name and phone number." : "حدّث اسمك ورقم هاتفك لتخصيص تجربة أسرتك."}
                  </p>
                </div>
                <form onSubmit={saveProfileDetails} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label htmlFor="profile-name" className="block text-sm font-bold">{lang === "en" ? "Full name" : "الاسم الكامل"}</label>
                    <input
                      id="profile-name"
                      maxLength={150}
                      className="min-h-12 w-full rounded-xl border bg-white px-4"
                      placeholder={lang === "en" ? "Your name" : "اسمك"}
                      value={profileNameInput}
                      onChange={(e) => setProfileNameInput(e.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label htmlFor="profile-phone" className="block text-sm font-bold">{lang === "en" ? "Mobile phone (optional)" : "رقم الموبايل (اختياري)"}</label>
                    <input
                      id="profile-phone"
                      dir="ltr"
                      maxLength={32}
                      className="min-h-12 w-full rounded-xl border bg-white px-4"
                      placeholder="01xxxxxxxxx"
                      value={profilePhoneInput}
                      onChange={(e) => setProfilePhoneInput(e.target.value)}
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={profileBusy}
                    className="min-h-12 rounded-xl bg-brand font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50 sm:col-span-2"
                  >
                    {profileBusy ? (lang === "en" ? "Saving..." : "جاري الحفظ…") : lang === "en" ? "Save profile" : "حفظ البيانات الشخصية"}
                  </button>
                </form>
              </section>
            )}

            {token && householdLoadState === "ready" && !householdId && (
              <section className="fw-card mx-auto w-full max-w-2xl space-y-4 p-6 sm:p-8">
                <div className="space-y-1">
                  <h2 className="text-xl font-extrabold">إعداد أسرتك</h2>
                  <p className="text-sm text-muted">أنشئ الأسرة أولًا، ثم سجّل حساسيات أفرادها لتصفية الوصفات.</p>
                </div>
                <form onSubmit={createHousehold} className="space-y-4">
                  <div className="space-y-1.5">
                    <label htmlFor="household-name" className="block text-sm font-bold">اسم الأسرة</label>
                    <input
                      id="household-name"
                      required
                      maxLength={120}
                      className="min-h-12 w-full rounded-xl border bg-white px-4"
                      placeholder="مثال: أسرتي"
                      value={householdNameInput}
                      onChange={(event) => setHouseholdNameInput(event.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label htmlFor="household-size" className="block text-sm font-bold">عدد أفراد الأسرة</label>
                    <input
                      id="household-size"
                      type="number"
                      min={1}
                      max={50}
                      required
                      className="min-h-12 w-full rounded-xl border bg-white px-4"
                      value={householdSize}
                      onChange={(event) => setHouseholdSize(Number(event.target.value))}
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={setupBusy || !householdNameInput.trim()}
                    className="min-h-12 w-full rounded-xl bg-brand font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
                  >
                    {setupBusy ? "جاري الحفظ…" : "إنشاء الأسرة"}
                  </button>
                </form>
                {setupFeedback && <Banner tone={setupFeedback.tone}>{setupFeedback.text}</Banner>}
              </section>
            )}

            {token && householdLoadState === "ready" && household && (
              <FamilyHubPanel
                lang={lang}
                token={token}
                household={household}
                memberProfiles={memberProfiles}
                constraints={constraints}
                allergenLabels={localizedAllergenLabels}
                allergenCodes={ALLERGEN_CODES}
                onHouseholdUpdated={(updated) => {
                  setHousehold(updated);
                  setHouseholdName(updated.name);
                }}
                onMembersChanged={(nextMembers) => setMemberProfiles(nextMembers)}
                onConstraintsChanged={(nextConstraints) => {
                  setConstraints(nextConstraints);
                  setConstraintsLoadState("ready");
                }}
              />
            )}
          </div>
        )}

        {reactionToast && (
          <div className="fw-celebrate mx-auto mb-4 max-w-2xl rounded-2xl border border-safe/30 bg-safe-soft px-4 py-3 text-center text-sm font-bold text-safe shadow-xs">
            {reactionToast}
          </div>
        )}

        {tab === "copilot" && (
          <CopilotPanel
            lang={lang}
            token={token}
            householdId={householdId}
            firstName={firstName}
            hasVerifiedConstraints={hasVerifiedConstraints}
            targetScope={mealTargetScope}
            targetMemberIds={selectedMealMemberIds}
            savedRecipeIds={savedRecipeSet}
            cookedRecipeIds={cookedRecipeSet}
            onToggleSave={handleToggleSaveRecipe}
            onMarkCooked={handleMarkRecipeCooked}
            onToggleDislike={handleToggleDislikeRecipe}
            onAddShoppingNeeds={addShoppingNeeds}
            onOpenShoppingList={() => setTab("shopping")}
            onOpenAccount={() => setTab("account")}
            scopeBar={mealScopeBarNode}
          />
        )}
        {tab === "plan" && (
          <Suspense fallback={portalLoadingFallback}>
            <MealPlannerPanel
              lang={lang}
              token={token}
              householdId={householdId}
              defaultBudgetEgp={household?.default_budget_egp ?? null}
              targetScope={mealTargetScope}
              targetMemberIds={selectedMealMemberIds}
              onAddShoppingNeeds={addShoppingNeeds}
              onOpenShoppingList={() => setTab("shopping")}
              onStoreCartUpdated={(openDrawer) => {
                setTab("store");
                setStoreInitialView("catalog");
                if (openDrawer) setCartDrawerOpen(true);
              }}
              onOpenAccount={() => setTab("account")}
              scopeBar={mealScopeBarNode}
            />
          </Suspense>
        )}
        {tab === "store" && (
          <Suspense fallback={portalLoadingFallback}>
            <StorefrontPanel
              lang={lang}
              token={token}
              householdId={householdId}
              initialQuery={storeSeedQuery}
              initialView={storeInitialView}
              onConsumeInitialQuery={() => setStoreSeedQuery(null)}
              onConsumeInitialView={() => setStoreInitialView(null)}
              cartDrawerOpen={cartDrawerOpen}
              onOpenCartDrawer={() => setCartDrawerOpen(true)}
              onCloseCartDrawer={() => setCartDrawerOpen(false)}
              onCartCountChange={setStoreCartCount}
              onOpenAccount={() => setTab("account")}
              onOrderPlaced={handleOrderPlaced}
              onInventorySynced={(addedCount) => {
                setInventoryRefreshKey((k) => k + 1);
                showReactionToast(
                  lang === "en"
                    ? `Synced ${addedCount} item(s) from your order into Pantry!`
                    : `تمت إضافة ${addedCount} أصناف من طلبك إلى مخزونك!`,
                );
              }}
            />
          </Suspense>
        )}
        {tab === "search" && (
          <SearchPanel
            lang={lang}
            token={token}
            householdId={householdId}
            hasVerifiedConstraints={hasVerifiedConstraints}
            targetScope={mealTargetScope}
            targetMemberIds={selectedMealMemberIds}
            savedRecipeIds={savedRecipeSet}
            dislikedRecipeIds={dislikedRecipeSet}
            cookedRecipeIds={cookedRecipeSet}
            cookedThisWeek={reactionState.cookedThisWeek}
            onToggleSave={handleToggleSaveRecipe}
            onMarkCooked={handleMarkRecipeCooked}
            onToggleDislike={handleToggleDislikeRecipe}
            onUndoDislike={handleUndoDislikeRecipe}
            initialQuery={recipeSeedQuery}
            onConsumeInitialQuery={() => setRecipeSeedQuery(null)}
            onAddShoppingNeeds={addShoppingNeeds}
            onOpenShoppingList={() => setTab("shopping")}
            scopeBar={mealScopeBarNode}
          />
        )}
        {tab === "shopping" && (
          <ShoppingListPanel
            lang={lang}
            token={token}
            items={shoppingItems}
            householdName={householdName}
            guestDraftCount={guestDraftCount}
            autoSyncToPantry={autoSyncShoppingToPantry}
            onToggleAutoSync={setAutoSyncShoppingToPantry}
            onMergeGuestDraft={mergeGuestShoppingDraft}
            onAddItems={addShoppingNeeds}
            onToggleChecked={toggleShoppingChecked}
            onRemoveItem={removeShoppingItem}
            onClearChecked={clearCheckedShoppingItems}
            onMoveToInventory={(item) => {
              setBarcodePrefill({
                suggestedName: item.name_ar,
                suggestedQuantity: /^\d+(?:\.\d+)?$/.test(item.quantity) ? item.quantity : "",
              });
              setTab("inventory");
            }}
            onShopInStore={(itemName) => {
              setStoreSeedQuery(itemName);
              setStoreInitialView("catalog");
              setTab("store");
            }}
          />
        )}
        {tab === "barcode" && (
          <BarcodePanel
            lang={lang}
            token={token}
            onAddToInventory={(product, barcode) => {
              setBarcodePrefill({ product, barcode });
              setTab("inventory");
            }}
            onAddShoppingNeeds={addShoppingNeeds}
          />
        )}
        {tab === "inventory" && (
          <InventoryPanel
            lang={lang}
            token={token}
            householdId={householdId}
            refreshKey={inventoryRefreshKey}
            barcodePrefill={barcodePrefill}
            onConsumePrefill={() => setBarcodePrefill(null)}
            onOpenAccountSetup={() => setTab("account")}
            onAddShoppingNeeds={addShoppingNeeds}
            onCookWithIngredient={(ingredientNameAr) => {
              setRecipeSeedQuery(ingredientNameAr);
              setTab("search");
            }}
            onBuyInStore={(itemName) => {
              setStoreSeedQuery(itemName);
              setStoreInitialView("catalog");
              setTab("store");
            }}
          />
        )}
      </main>

      <footer className="flex flex-col items-center gap-2 pt-4 pb-2 text-center text-xs font-medium text-muted sm:text-sm">
        {storeFlags.enable_customer_feedback && (
          <button
            type="button"
            onClick={() => setFeedbackOpen(true)}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-full border border-brand/30 bg-white px-4 text-xs font-extrabold text-brand shadow-xs hover:bg-brand-soft"
          >
            <span>💬</span>
            <span>{lang === "en" ? "Send Feedback / Report Issue" : "رأيك / بلّغ عن مشكلة"}</span>
          </button>
        )}
        <span>{t.footer}</span>
      </footer>

      <FeedbackModal
        open={feedbackOpen}
        onClose={() => setFeedbackOpen(false)}
        lang={lang}
        token={token}
        storeId={stores[0]?.id ?? null}
        householdId={householdId}
      />

      <NotificationsDrawer
        open={notifDrawerOpen}
        onClose={() => setNotifDrawerOpen(false)}
        lang={lang}
        token={token}
        notifications={notifications}
        onChanged={loadNotifications}
      />
    </div>
  );
}
