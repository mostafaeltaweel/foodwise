import { useEffect, useState, type FormEvent } from "react";
import type { Session } from "@supabase/supabase-js";
import { api, ApiError, type BarcodeResult, type CopilotAnswer, type RecipeSearchResult } from "./lib/api";
import { supabase } from "./lib/supabase";

type Tab = "copilot" | "search" | "barcode";

function Banner({ tone, children }: { tone: "warn" | "danger" | "ok"; children: React.ReactNode }) {
  const cls =
    tone === "danger"
      ? "bg-danger-soft text-danger border-danger/30"
      : tone === "ok"
        ? "bg-green-50 text-safe border-safe/30"
        : "bg-brand-soft text-brand border-brand/30";
  return <div className={`rounded-xl border p-3 text-sm ${cls}`}>{children}</div>;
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

function AuthBox({ session }: { session: Session | null }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  if (!supabase) return null;

  if (session) {
    return (
      <div className="flex items-center justify-between text-sm">
        <span className="text-muted">{session.user.email}</span>
        <button className="text-brand font-semibold" onClick={() => supabase!.auth.signOut()}>
          تسجيل خروج
        </button>
      </div>
    );
  }
  const submit = async (mode: "in" | "up") => {
    setMsg(null);
    const fn = mode === "in" ? supabase!.auth.signInWithPassword : supabase!.auth.signUp;
    const { error } = await fn.call(supabase!.auth, { email, password });
    setMsg(error ? error.message : mode === "up" ? "تحقق من بريدك لتأكيد الحساب" : null);
  };
  return (
    <div className="space-y-2">
      <input className="w-full rounded-lg border p-2" placeholder="البريد الإلكتروني" value={email} onChange={(e) => setEmail(e.target.value)} />
      <input className="w-full rounded-lg border p-2" type="password" placeholder="كلمة المرور" value={password} onChange={(e) => setPassword(e.target.value)} />
      <div className="flex gap-2">
        <button className="flex-1 rounded-lg bg-brand py-2 font-semibold text-white" onClick={() => submit("in")}>دخول</button>
        <button className="flex-1 rounded-lg border border-brand py-2 font-semibold text-brand" onClick={() => submit("up")}>حساب جديد</button>
      </div>
      {msg && <Banner tone="warn">{msg}</Banner>}
    </div>
  );
}

function CopilotPanel({ token, householdId }: { token: string | null; householdId: string | null }) {
  const [q, setQ] = useState("");
  const [ans, setAns] = useState<CopilotAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const ask = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      setAns(await api.copilot(q, householdId, token));
    } catch (x) {
      setErr(x instanceof ApiError && x.status === 429 ? "طلبات كثيرة، حاول بعد قليل" : (x as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3">
      <form onSubmit={ask} className="flex gap-2">
        <input className="flex-1 rounded-xl border bg-white p-3" placeholder="اسأل مساعد المطبخ… (مثال: أكلة مصرية بدون ألبان)" value={q} onChange={(e) => setQ(e.target.value)} />
        <button disabled={busy} className="rounded-xl bg-brand px-4 font-semibold text-white disabled:opacity-50">{busy ? "…" : "اسأل"}</button>
      </form>
      {err && <Banner tone="danger">{err}</Banner>}
      {ans && (
        <div className="space-y-3">
          <div className="rounded-2xl bg-white p-4 shadow-sm whitespace-pre-line">{ans.answer_ar}</div>
          {ans.safety_notices_ar.length > 0 && (
            <Banner tone="danger">
              <div className="font-semibold">🛡️ درع الحساسية</div>
              <ul className="list-disc pr-5">{ans.safety_notices_ar.map((n) => <li key={n}>{n}</li>)}</ul>
            </Banner>
          )}
          {ans.recommendations.map((r) => (
            <div key={r.slug} className="rounded-2xl bg-white p-4 shadow-sm">
              <div className="flex items-center justify-between">
                <h3 className="font-bold">{r.title_ar}</h3>
                <span className="rounded-full bg-green-50 px-2 py-0.5 text-xs text-safe">✓ آمن لحساسيتك</span>
              </div>
              <p className="text-sm text-muted">{r.reason_ar}</p>
              {r.missing_ingredient_slugs.length > 0 && <p className="text-xs text-muted">ينقصك: {r.missing_ingredient_slugs.join("، ")}</p>}
              <div className="mt-2 flex gap-3 text-sm">
                <a className="text-brand" href={r.source_url} target="_blank" rel="noreferrer">المصدر</a>
                <a className="text-danger" href={`https://www.youtube.com/results?search_query=${encodeURIComponent(r.title_ar + " " + r.title_en)}`} target="_blank" rel="noreferrer">▶ فيديو التحضير</a>
              </div>
            </div>
          ))}
          <p className="text-xs text-muted">الوضع: {ans.generation_mode}{ans.model_used ? ` · ${ans.model_used}` : ""}</p>
        </div>
      )}
    </div>
  );
}

function SearchPanel({ token, householdId }: { token: string | null; householdId: string | null }) {
  const [q, setQ] = useState("");
  const [res, setRes] = useState<RecipeSearchResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const go = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      setRes(await api.searchRecipes(q, householdId, token));
    } catch (x) {
      setErr((x as Error).message);
    }
  };
  return (
    <div className="space-y-3">
      <form onSubmit={go} className="flex gap-2">
        <input className="flex-1 rounded-xl border bg-white p-3" placeholder="ابحث عن وصفة…" value={q} onChange={(e) => setQ(e.target.value)} />
        <button className="rounded-xl bg-brand px-4 font-semibold text-white">بحث</button>
      </form>
      {err && <Banner tone="danger">{err}</Banner>}
      {res && res.safety_notices_ar.length > 0 && <Banner tone="danger">{res.safety_notices_ar.join(" · ")}</Banner>}
      <div className="grid grid-cols-2 gap-3">
        {res?.recipes.map((r) => (
          <a key={r.slug} href={r.citation.source_url} target="_blank" rel="noreferrer" className="overflow-hidden rounded-2xl bg-white shadow-sm">
            {r.image_url && <img src={r.image_url} alt={r.title_ar} className="h-28 w-full object-cover" loading="lazy" />}
            <div className="p-2 text-sm font-semibold">{r.title_ar}</div>
          </a>
        ))}
      </div>
    </div>
  );
}

function BarcodePanel() {
  const [ean, setEan] = useState("");
  const [res, setRes] = useState<BarcodeResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const go = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      setRes(await api.barcode(ean.trim()));
    } catch (x) {
      setErr((x as Error).message);
    }
  };
  return (
    <div className="space-y-3">
      <form onSubmit={go} className="flex gap-2">
        <input inputMode="numeric" className="flex-1 rounded-xl border bg-white p-3" placeholder="أدخل الباركود (مثال 6221007032700)" value={ean} onChange={(e) => setEan(e.target.value)} />
        <button className="rounded-xl bg-brand px-4 font-semibold text-white">بحث</button>
      </form>
      <p className="text-xs text-muted">ماسح الكاميرا (html5-qrcode) يُضاف في الخطوة التالية.</p>
      {err && <Banner tone="danger">{err}</Banner>}
      {res?.product && (
        <div className="flex gap-3 rounded-2xl bg-white p-3 shadow-sm">
          {res.product.image_url && <img src={res.product.image_url} alt="" className="h-20 w-20 rounded-lg object-cover" />}
          <div>
            <div className="font-bold">{res.product.name_ar}</div>
            <div className="text-sm text-muted">{res.product.brand}</div>
            {res.is_estimated && <span className="text-xs text-brand">تقديري</span>}
          </div>
        </div>
      )}
      {res && !res.product && <Banner tone="warn">{res.notice ?? "المنتج غير موجود"}</Banner>}
    </div>
  );
}

export default function App() {
  const warm = useBackendWarmup();
  const [tab, setTab] = useState<Tab>("copilot");
  const [session, setSession] = useState<Session | null>(null);
  const [householdId, setHouseholdId] = useState<string | null>(null);

  useEffect(() => {
    if (!supabase) return;
    supabase.auth.getSession().then(({ data }) => setSession(data.session));
    const { data } = supabase.auth.onAuthStateChange((_e, s) => setSession(s));
    return () => data.subscription.unsubscribe();
  }, []);

  const token = session?.access_token ?? null;
  useEffect(() => {
    if (!token) {
      setHouseholdId(null);
      return;
    }
    api.households(token).then((h) => setHouseholdId(h[0]?.id ?? null)).catch(() => setHouseholdId(null));
  }, [token]);

  const tabs: [Tab, string][] = [["copilot", "المساعد"], ["search", "الوصفات"], ["barcode", "الباركود"]];
  return (
    <div className="mx-auto min-h-screen max-w-md space-y-4 p-4 pb-24">
      <header className="rounded-2xl bg-brand p-4 text-white">
        <h1 className="text-xl font-bold">FoodWise AI 🍽️</h1>
        <p className="text-sm opacity-90">مساعد مطبخك الآمن لحساسيتك</p>
      </header>
      {warm === "warming" && <Banner tone="warn">⏳ جاري تشغيل الخادم (قد يستغرق حتى دقيقة في أول زيارة)…</Banner>}
      {warm === "down" && <Banner tone="danger">تعذّر الاتصال بالخادم. حاول لاحقًا.</Banner>}
      <AuthBox session={session} />
      {token && !householdId && <Banner tone="warn">لا توجد أسرة بعد — فلاتر الحساسية تعمل بعد إنشاء أسرة وإضافة قيودها.</Banner>}
      {tab === "copilot" && <CopilotPanel token={token} householdId={householdId} />}
      {tab === "search" && <SearchPanel token={token} householdId={householdId} />}
      {tab === "barcode" && <BarcodePanel />}
      <nav className="fixed inset-x-0 bottom-0 mx-auto flex max-w-md border-t bg-white">
        {tabs.map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)} className={`flex-1 py-3 text-sm font-semibold ${tab === k ? "text-brand" : "text-muted"}`}>
            {label}
          </button>
        ))}
      </nav>
    </div>
  );
}
