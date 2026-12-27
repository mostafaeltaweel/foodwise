import { useState, type FormEvent } from "react";
import {
  findMatchingShoppingItems,
  isSpeechSynthesisSupported,
  parseShoppingConversationTurn,
  speakArabicText,
  stopSpeakingArabic,
  useArabicVoiceInput,
} from "./lib/voiceAndShoppingNlp";

export interface ShoppingNeedItem {
  id: string;
  name_ar: string;
  quantity: string;
  unit_label: string;
  note: string;
  source: "manual" | "recipe" | "barcode" | "pantry";
  ingredient_slug?: string | null;
  barcode?: string | null;
  checked: boolean;
  created_at: string;
}

export interface NewShoppingNeedInput {
  name_ar: string;
  quantity?: string;
  unit_label?: string;
  note?: string;
  source?: ShoppingNeedItem["source"];
  ingredient_slug?: string | null;
  barcode?: string | null;
}

interface ShoppingChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
}

const STORAGE_PREFIX = "foodwise_shopping_needs_v1:";

const SHOPPING_UNITS = [
  "عبوة",
  "كجم",
  "جرام",
  "لتر",
  "ملليلتر",
  "قطعة",
  "ربطة",
  "كرتونة",
];

const QUICK_GROCERY_STAPLES: { icon: string; name: string; qty: string; unit: string }[] = [
  { icon: "🥛", name: "لبن طازج", qty: "1", unit: "لتر" },
  { icon: "🥚", name: "بيض", qty: "1", unit: "كرتونة" },
  { icon: "🫓", name: "عيش بلدي", qty: "10", unit: "قطعة" },
  { icon: "🍚", name: "أرز مصري", qty: "1", unit: "كجم" },
  { icon: "🍝", name: "مكرونة", qty: "2", unit: "عبوة" },
  { icon: "🫒", name: "زيت طهي", qty: "1", unit: "لتر" },
  { icon: "🍅", name: "طماطم", qty: "1", unit: "كجم" },
  { icon: "🧅", name: "بصل", qty: "1", unit: "كجم" },
  { icon: "🥔", name: "بطاطس", qty: "1", unit: "كجم" },
  { icon: "🍗", name: "صدور دجاج", qty: "1", unit: "كجم" },
  { icon: "🧀", name: "جبنة بيضاء", qty: "500", unit: "جرام" },
  { icon: "🧄", name: "ثوم", qty: "250", unit: "جرام" },
];

const VOICE_EXAMPLES = [
  "هات ٢ كيلو طماطم ولتر لبن وكرتونة بيض",
  "محتاج نص كيلو جبنة قريش و١٠ عيش بلدي",
  "اشتريت اللبن والبيض",
  "إيه اللي ناقص في مشترياتي؟",
];

const SOURCE_BADGES: Record<ShoppingNeedItem["source"], string> = {
  manual: "إضافة يدوية",
  recipe: "نواقص وصفة",
  barcode: "من الباركود",
  pantry: "تعويض مخزون",
};

export function shoppingStorageKey(householdId: string | null): string {
  return `${STORAGE_PREFIX}${householdId ?? "guest"}`;
}

export function loadShoppingNeeds(householdId: string | null): ShoppingNeedItem[] {
  try {
    const raw = window.localStorage.getItem(shoppingStorageKey(householdId));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? (parsed as ShoppingNeedItem[]) : [];
  } catch {
    return [];
  }
}

export function saveShoppingNeeds(householdId: string | null, items: ShoppingNeedItem[]): void {
  try {
    window.localStorage.setItem(shoppingStorageKey(householdId), JSON.stringify(items));
  } catch {
    /* ignore storage quota errors */
  }
}

export function buildShoppingNeedItem(input: NewShoppingNeedInput): ShoppingNeedItem {
  const randomId =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  return {
    id: randomId,
    name_ar: input.name_ar.trim(),
    quantity: (input.quantity ?? "").trim(),
    unit_label: (input.unit_label ?? "").trim(),
    note: (input.note ?? "").trim(),
    source: input.source ?? "manual",
    ingredient_slug: input.ingredient_slug ?? null,
    barcode: input.barcode ?? null,
    checked: false,
    created_at: new Date().toISOString(),
  };
}

export function formatShoppingListText(items: ShoppingNeedItem[], householdName?: string): string {
  const pending = items.filter((item) => !item.checked);
  const target = pending.length > 0 ? pending : items;
  const header = `🛒 قائمة مشتريات ${householdName?.trim() ? householdName.trim() : "البيت"} — FoodWise AI`;
  const lines = target.map((item, index) => {
    const qtyPart = item.quantity ? ` (${item.quantity}${item.unit_label ? ` ${item.unit_label}` : ""})` : "";
    const notePart = item.note ? ` — ${item.note}` : "";
    return `${index + 1}. ${item.name_ar}${qtyPart}${notePart}`;
  });
  return [header, ...lines].join("\n");
}

export function ShoppingListPanel({
  token,
  items,
  householdName,
  guestDraftCount,
  onMergeGuestDraft,
  onAddItems,
  onToggleChecked,
  onRemoveItem,
  onClearChecked,
  onMoveToInventory,
}: {
  token?: string | null;
  items: ShoppingNeedItem[];
  householdName: string;
  guestDraftCount: number;
  onMergeGuestDraft: () => void;
  onAddItems: (inputs: NewShoppingNeedInput[]) => void;
  onToggleChecked: (id: string) => void;
  onRemoveItem: (id: string) => void;
  onClearChecked: () => void;
  onMoveToInventory: (item: ShoppingNeedItem) => void;
}) {
  const [chatInput, setChatInput] = useState("");
  const [messages, setMessages] = useState<ShoppingChatMessage[]>([]);
  const [autoSpeak, setAutoSpeak] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [nameInput, setNameInput] = useState("");
  const [qtyInput, setQtyInput] = useState("1");
  const [unitInput, setUnitInput] = useState("عبوة");
  const [noteInput, setNoteInput] = useState("");
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null);
  const [lastChipAdded, setLastChipAdded] = useState<string | null>(null);

  const pendingItems = items.filter((item) => !item.checked);
  const boughtItems = items.filter((item) => item.checked);
  const progressPct = items.length > 0 ? Math.round((boughtItems.length / items.length) * 100) : 0;

  const pushConversation = (userText: string, replyText: string, speakReply = autoSpeak) => {
    const baseId = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setMessages((prev) => [
      ...prev.slice(-6),
      { id: `${baseId}-u`, role: "user", text: userText },
      { id: `${baseId}-a`, role: "assistant", text: replyText },
    ]);
    if (speakReply && isSpeechSynthesisSupported()) {
      setSpeaking(true);
      speakArabicText(replyText, () => setSpeaking(false));
    }
  };

  const executeConversationalCommand = (rawText: string, triggeredByVoice = false) => {
    const clean = rawText.trim();
    if (!clean) return;
    const action = parseShoppingConversationTurn(clean);
    if (!action) {
      pushConversation(
        clean,
        "لم ألتقط اسم الصنف بوضوح. جرّب مثلًا: «هات ٢ كيلو طماطم ولتر لبن» أو «اشتريت اللبن».",
        triggeredByVoice || autoSpeak,
      );
      return;
    }

    if (action.kind === "read_list") {
      if (pendingItems.length === 0) {
        pushConversation(
          clean,
          boughtItems.length > 0
            ? `أنجزت كل المطلوب! لديك ${boughtItems.length} أصناف مشتراة جاهزة للنقل إلى مخزونك.`
            : "قائمة مشترياتك فارغة تمامًا الآن. قل لي ماذا تحتاج وسأسجله فورًا!",
          true,
        );
      } else {
        const summary = pendingItems
          .map((item) => `${item.name_ar}${item.quantity ? ` (${item.quantity} ${item.unit_label})` : ""}`)
          .join("، ");
        pushConversation(
          clean,
          `باقي في مشترياتك ${pendingItems.length} أصناف: ${summary}.`,
          true,
        );
      }
      return;
    }

    if (action.kind === "clear_checked") {
      if (boughtItems.length === 0) {
        pushConversation(clean, "لا توجد أصناف مشتراة لمسحها حاليًا.", triggeredByVoice || autoSpeak);
      } else {
        const count = boughtItems.length;
        onClearChecked();
        pushConversation(clean, `تم مسح ${count} أصناف مشتراة من القائمة.`, triggeredByVoice || autoSpeak);
      }
      return;
    }

    if (action.kind === "mark_bought") {
      const matches = findMatchingShoppingItems(items, action.targets, true);
      if (matches.length === 0) {
        pushConversation(
          clean,
          `لم أجد «${action.targets.join("، ")}» ضمن الأصناف المطلوبة حاليًا.`,
          triggeredByVoice || autoSpeak,
        );
      } else {
        for (const match of matches) onToggleChecked(match.id);
        pushConversation(
          clean,
          `ممتاز! علّمت (${matches.map((m) => m.name_ar).join("، ")}) كتمّ الشراء ✓ — يمكنك نقلها لمخزونك الآن.`,
          triggeredByVoice || autoSpeak,
        );
      }
      return;
    }

    if (action.kind === "remove_items") {
      const matches = findMatchingShoppingItems(items, action.targets, false);
      if (matches.length === 0) {
        pushConversation(
          clean,
          `لم أجد «${action.targets.join("، ")}» في قائمة مشترياتك.`,
          triggeredByVoice || autoSpeak,
        );
      } else {
        for (const match of matches) onRemoveItem(match.id);
        pushConversation(
          clean,
          `تم حذف (${matches.map((m) => m.name_ar).join("، ")}) من قائمة المشتريات.`,
          triggeredByVoice || autoSpeak,
        );
      }
      return;
    }

    onAddItems(action.items);
    const addedSummary = action.items
      .map((item) => `${item.name_ar} (${item.quantity ?? "1"} ${item.unit_label ?? "عبوة"})`)
      .join("، ");
    pushConversation(
      clean,
      `تمت الإضافة لقائمتك: ${addedSummary}.`,
      triggeredByVoice || autoSpeak,
    );
  };

  const voice = useArabicVoiceInput((transcript) => {
    setChatInput("");
    executeConversationalCommand(transcript, true);
  }, token);

  const handleChatSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!chatInput.trim()) return;
    const text = chatInput.trim();
    setChatInput("");
    executeConversationalCommand(text, false);
  };

  const handleManualAdd = (event: FormEvent) => {
    event.preventDefault();
    if (!nameInput.trim()) return;
    onAddItems([
      {
        name_ar: nameInput.trim(),
        quantity: qtyInput.trim(),
        unit_label: unitInput,
        note: noteInput.trim(),
        source: "manual",
      },
    ]);
    setNameInput("");
    setQtyInput("1");
    setNoteInput("");
  };

  const handleQuickChip = (staple: { name: string; qty: string; unit: string }) => {
    onAddItems([
      {
        name_ar: staple.name,
        quantity: staple.qty,
        unit_label: staple.unit,
        source: "manual",
      },
    ]);
    setLastChipAdded(staple.name);
    window.setTimeout(() => {
      setLastChipAdded((current) => (current === staple.name ? null : current));
    }, 1100);
  };

  const readListAloud = () => {
    if (speaking) {
      stopSpeakingArabic();
      setSpeaking(false);
      return;
    }
    const text =
      pendingItems.length > 0
        ? `لديك في قائمة المشتريات ${pendingItems.length} أصناف: ` +
          pendingItems.map((i) => `${i.name_ar} ${i.quantity} ${i.unit_label}`).join("، و ")
        : "قائمة مشترياتك مكتملة أو فارغة حاليًا.";
    setSpeaking(true);
    speakArabicText(text, () => setSpeaking(false));
  };

  const copyToClipboard = async () => {
    if (items.length === 0) return;
    const text = formatShoppingListText(items, householdName);
    try {
      await navigator.clipboard.writeText(text);
      setCopiedNotice("✓ تم نسخ قائمة المشتريات للحافظة — جاهزة للإرسال.");
      window.setTimeout(() => setCopiedNotice(null), 3200);
    } catch {
      setCopiedNotice("تعذر النسخ التلقائي؛ يمكنك المشاركة عبر واتساب مباشرة.");
    }
  };

  const whatsappHref =
    items.length > 0
      ? `https://wa.me/?text=${encodeURIComponent(formatShoppingListText(items, householdName))}`
      : "#";

  return (
    <div className="fw-enter mx-auto w-full max-w-4xl space-y-6">
      {guestDraftCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-3xl border border-brand/30 bg-brand-soft px-5 py-4 text-sm">
          <span className="font-medium">لديك {guestDraftCount} صنف في مسودة الزائر قبل تسجيل الدخول. هل تريد ضمها لقائمة أسرتك؟</span>
          <button
            type="button"
            onClick={onMergeGuestDraft}
            className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white shadow-sm hover:bg-brand-hover"
          >
            دمج المسودة الآن
          </button>
        </div>
      )}

      <section className="fw-card space-y-6 p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-soft px-3 py-1 text-xs font-bold text-brand">
              🎙️ تحدث أو اكتب بحرية مع قائمتك
            </span>
            <h2 className="text-2xl font-extrabold text-ink">قائمة مشترياتي الذكية</h2>
            <p className="max-w-xl text-sm leading-relaxed text-muted">
              قل طلبات البيت في جملة واحدة بصوتك (مثل: «هات ٢ كيلو طماطم ولتر لبن وكرتونة بيض») أو قل «اشتريت اللبن» أو «إيه اللي ناقص؟»!
            </p>
          </div>
          <div className="flex flex-wrap gap-2 text-xs sm:text-sm">
            {isSpeechSynthesisSupported() && (
              <button
                type="button"
                onClick={readListAloud}
                className={`min-h-11 rounded-xl border px-3.5 font-bold ${
                  speaking ? "border-brand bg-brand-soft text-brand" : "bg-surface text-ink hover:bg-surface-subtle"
                }`}
              >
                {speaking ? "⏹ إيقاف القراءة" : "🔊 اسمع القائمة"}
              </button>
            )}
            {items.length > 0 && (
              <>
                <button
                  type="button"
                  onClick={() => void copyToClipboard()}
                  className="min-h-11 rounded-xl border bg-surface px-3.5 font-semibold text-ink hover:bg-surface-subtle"
                >
                  📋 نسخ
                </button>
                <a
                  href={whatsappHref}
                  target="_blank"
                  rel="noreferrer"
                  className="flex min-h-11 items-center rounded-xl bg-safe px-4 font-bold text-white shadow-sm hover:opacity-95"
                >
                  📲 واتساب
                </a>
              </>
            )}
          </div>
        </div>

        {/* Conversational Voice + Natural Language Bar */}
        <div className="space-y-3.5 rounded-3xl border border-brand/25 bg-gradient-to-b from-brand-soft/65 to-canvas/70 p-4 sm:p-5">
          <form onSubmit={handleChatSubmit} className="flex flex-col gap-2.5 sm:flex-row">
            <button
              type="button"
              disabled={voice.transcribing}
              onClick={voice.toggleListening}
              aria-pressed={voice.listening}
              className={`flex min-h-13 shrink-0 items-center justify-center gap-2 rounded-2xl px-5 text-sm font-extrabold shadow-xs disabled:opacity-60 ${
                voice.listening
                  ? "animate-pulse bg-danger text-white"
                  : "border-2 border-brand bg-white text-brand hover:bg-brand hover:text-white"
              }`}
            >
              <span className="text-lg">{voice.transcribing ? "⏳" : voice.listening ? "🔴" : "🎤"}</span>
              <span>
                {voice.transcribing
                  ? "جاري التحويل…"
                  : voice.listening
                    ? "اضغط لإرسال الصوت"
                    : "تحدث بصوتك"}
              </span>
            </button>
            <input
              className="min-h-13 min-w-0 flex-1 rounded-2xl border bg-white px-4 text-base placeholder:text-muted/80"
              placeholder="قل أو اكتب: هات ٢ كيلو طماطم ولتر لبن… أو: اشتريت اللبن"
              value={(voice.listening || voice.transcribing) && voice.interimText ? voice.interimText : chatInput}
              readOnly={voice.listening || voice.transcribing}
              onChange={(event) => setChatInput(event.target.value)}
            />
            <button
              type="submit"
              disabled={!chatInput.trim() || voice.listening || voice.transcribing}
              className="min-h-13 rounded-2xl bg-brand px-6 text-sm font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
            >
              نفّذ
            </button>
          </form>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-bold text-muted">جرّب أن تقول:</span>
              {VOICE_EXAMPLES.map((example) => (
                <button
                  key={example}
                  type="button"
                  onClick={() => executeConversationalCommand(example, false)}
                  className="rounded-full border bg-white px-3 py-1 font-medium text-ink hover:border-brand hover:text-brand"
                >
                  «{example}»
                </button>
              ))}
            </div>
            {isSpeechSynthesisSupported() && (
              <label className="flex cursor-pointer items-center gap-1.5 font-semibold text-muted">
                <input
                  type="checkbox"
                  checked={autoSpeak}
                  onChange={(e) => setAutoSpeak(e.target.checked)}
                  className="accent-brand"
                />
                <span>رد صوتي تلقائي</span>
              </label>
            )}
          </div>

          {voice.voiceError && (
            <p className="rounded-2xl border border-danger/25 bg-danger-soft px-4 py-2.5 text-xs font-semibold text-danger">
              {voice.voiceError}
            </p>
          )}

          {messages.length > 0 && (
            <div className="max-h-52 space-y-2 overflow-y-auto rounded-2xl bg-white/90 p-3.5 text-sm">
              {messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`flex ${msg.role === "user" ? "justify-start" : "justify-end"}`}
                >
                  <div
                    className={`max-w-[88%] rounded-2xl px-4 py-2.5 leading-relaxed ${
                      msg.role === "user"
                        ? "bg-surface-subtle font-semibold text-ink"
                        : "border border-safe/25 bg-safe-soft font-semibold text-safe"
                    }`}
                  >
                    {msg.role === "user" ? `🗣️ ${msg.text}` : `🤖 ${msg.text}`}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {items.length > 0 && (
          <div className="space-y-2.5 rounded-2xl bg-surface-subtle/80 p-4">
            <div className="flex items-center justify-between text-xs font-bold">
              <span className="text-ink">
                {progressPct === 100
                  ? "🎉 اكتملت كل مشترياتك اليوم!"
                  : `تقدّم التسوق: تم شراء ${boughtItems.length} من ${items.length} أصناف`}
              </span>
              <span className={progressPct === 100 ? "text-safe" : "text-brand"}>{progressPct}%</span>
            </div>
            <div className="h-2.5 w-full overflow-hidden rounded-full bg-white">
              <div
                className={`h-full rounded-full transition-all duration-500 ${progressPct === 100 ? "bg-safe" : "bg-brand"}`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>
        )}

        {copiedNotice && (
          <p className="rounded-2xl border border-safe/30 bg-safe-soft px-4 py-3 text-sm font-semibold text-safe">
            {copiedNotice}
          </p>
        )}

        <div className="space-y-2.5">
          <p className="text-xs font-bold text-muted">⚡ أو أضف بلمسة واحدة من أساسيات البيت المصري:</p>
          <div className="flex flex-wrap gap-2">
            {QUICK_GROCERY_STAPLES.map((staple) => {
              const justAdded = lastChipAdded === staple.name;
              return (
                <button
                  key={staple.name}
                  type="button"
                  onClick={() => handleQuickChip(staple)}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3.5 py-2 text-xs font-semibold ${
                    justAdded
                      ? "border-safe bg-safe-soft text-safe"
                      : "bg-white text-ink hover:border-brand hover:bg-brand-soft/60 hover:text-brand"
                  }`}
                >
                  <span>{justAdded ? "✓" : staple.icon}</span>
                  <span>{staple.name}</span>
                </button>
              );
            })}
          </div>
        </div>

        <details className="rounded-2xl border bg-canvas/70 px-4 py-3">
          <summary className="cursor-pointer text-xs font-bold text-muted hover:text-brand">
            ➕ إضافة تفصيلية بحقول الكمية والوحدة والملاحظة
          </summary>
          <form onSubmit={handleManualAdd} className="mt-3.5 space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_6.5rem_8.5rem]">
              <input
                required
                maxLength={120}
                placeholder="اسم الصنف"
                className="min-h-11 rounded-xl border bg-white px-4 text-sm"
                value={nameInput}
                onChange={(event) => setNameInput(event.target.value)}
              />
              <input
                type="text"
                inputMode="decimal"
                maxLength={16}
                placeholder="الكمية"
                className="min-h-11 rounded-xl border bg-white px-3 text-center text-sm font-semibold"
                value={qtyInput}
                onChange={(event) => setQtyInput(event.target.value)}
              />
              <select
                aria-label="وحدة الشراء"
                className="min-h-11 rounded-xl border bg-white px-3 text-sm font-medium"
                value={unitInput}
                onChange={(event) => setUnitInput(event.target.value)}
              >
                {SHOPPING_UNITS.map((unit) => (
                  <option key={unit} value={unit}>
                    {unit}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex flex-col gap-3 sm:flex-row">
              <input
                maxLength={140}
                placeholder="ملاحظة اختيارية (مثال: كامل الدسم / بلدي طازج)"
                className="min-h-11 min-w-0 flex-1 rounded-xl border bg-white px-4 text-sm"
                value={noteInput}
                onChange={(event) => setNoteInput(event.target.value)}
              />
              <button
                type="submit"
                disabled={!nameInput.trim()}
                className="min-h-11 rounded-xl bg-brand px-5 text-sm font-bold text-white shadow-sm hover:bg-brand-hover disabled:opacity-50"
              >
                + أضف
              </button>
            </div>
          </form>
        </details>
      </section>

      <section className="space-y-4">
        <div className="flex items-center justify-between px-1">
          <h3 className="text-lg font-extrabold">مطلوب شراؤه ({pendingItems.length})</h3>
          {boughtItems.length > 0 && (
            <button
              type="button"
              onClick={onClearChecked}
              className="text-xs font-bold text-danger hover:underline"
            >
              مسح ما تم شراؤه ({boughtItems.length})
            </button>
          )}
        </div>

        {items.length === 0 && (
          <div className="fw-card space-y-2 p-10 text-center">
            <div className="text-4xl">🧺</div>
            <h4 className="text-base font-bold text-ink">قائمتك جاهزة تستمع لك</h4>
            <p className="mx-auto max-w-md text-sm text-muted">
              اضغط زر «🎤 تحدث بصوتك» بالأعلى وقل طلبات البيت في جملة واحدة، أو اختر من الشرائح السريعة والوصفات!
            </p>
          </div>
        )}

        <div className="space-y-3">
          {pendingItems.map((item) => (
            <article
              key={item.id}
              className="fw-card-interactive flex flex-wrap items-center justify-between gap-4 p-4 sm:px-6"
            >
              <label className="flex min-w-0 flex-1 cursor-pointer items-start gap-3.5">
                <input
                  type="checkbox"
                  checked={item.checked}
                  onChange={() => onToggleChecked(item.id)}
                  className="mt-1 h-5 w-5 rounded accent-brand"
                />
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-base font-bold text-ink">{item.name_ar}</span>
                    {item.quantity && (
                      <span className="rounded-full bg-surface-subtle px-3 py-0.5 text-xs font-bold text-ink">
                        {item.quantity} {item.unit_label}
                      </span>
                    )}
                    <span className="rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-semibold text-brand">
                      {SOURCE_BADGES[item.source]}
                    </span>
                  </div>
                  {item.note && <p className="text-xs leading-relaxed text-muted">{item.note}</p>}
                </div>
              </label>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => onToggleChecked(item.id)}
                  className="min-h-10 rounded-xl border border-safe/35 bg-safe-soft px-3.5 text-xs font-bold text-safe hover:bg-safe hover:text-white"
                >
                  تم الشراء ✓
                </button>
                <button
                  type="button"
                  aria-label={`حذف ${item.name_ar}`}
                  onClick={() => onRemoveItem(item.id)}
                  className="min-h-10 rounded-xl border px-3 text-xs text-muted hover:border-danger hover:bg-danger-soft hover:text-danger"
                >
                  ✕
                </button>
              </div>
            </article>
          ))}
        </div>

        {boughtItems.length > 0 && (
          <div className="space-y-3 pt-3">
            <h4 className="px-1 text-sm font-bold text-muted">
              ✓ تم شراؤه ({boughtItems.length}) — بضغطة واحدة انقله إلى مخزونك المنزلي
            </h4>
            {boughtItems.map((item) => (
              <article
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-dashed bg-white/75 p-4 sm:px-6"
              >
                <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-3.5">
                  <input
                    type="checkbox"
                    checked={item.checked}
                    onChange={() => onToggleChecked(item.id)}
                    className="h-5 w-5 accent-safe"
                  />
                  <div className="min-w-0">
                    <span className="text-base font-semibold text-muted line-through">{item.name_ar}</span>
                    {item.quantity && (
                      <span className="mr-2 text-xs text-muted">
                        ({item.quantity} {item.unit_label})
                      </span>
                    )}
                  </div>
                </label>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onMoveToInventory(item)}
                    className="min-h-10 rounded-xl bg-brand px-4 text-xs font-bold text-white shadow-sm hover:bg-brand-hover"
                  >
                    + انقل لمخزوني
                  </button>
                  <button
                    type="button"
                    aria-label={`حذف ${item.name_ar}`}
                    onClick={() => onRemoveItem(item.id)}
                    className="min-h-10 rounded-xl border px-3 text-xs text-muted hover:text-danger"
                  >
                    ✕
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
