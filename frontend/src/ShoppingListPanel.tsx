import { useState, type FormEvent } from "react";
import {
  CheckCircleIcon,
  CopyIcon,
  InlineVoiceMicButton,
  PlusIcon,
  ShareIcon,
  StoreIcon,
  TrashIcon,
} from "./components/Icons";
import { COPY, type Lang } from "./lib/i18n";
import {
  findMatchingShoppingItems,
  parseShoppingConversationTurn,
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
  synced_to_pantry?: boolean;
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

const STORAGE_PREFIX = "foodwise_shopping_needs_v1:";

const SHOPPING_UNITS: { ar: string; en: string }[] = [
  { ar: "عبوة", en: "pack" },
  { ar: "كجم", en: "kg" },
  { ar: "جرام", en: "g" },
  { ar: "لتر", en: "L" },
  { ar: "ملليلتر", en: "ml" },
  { ar: "قطعة", en: "pcs" },
  { ar: "ربطة", en: "bunch" },
  { ar: "كرتونة", en: "carton" },
];

const QUICK_GROCERY_STAPLES: { ar: string; en: string; qty: string; unitAr: string; unitEn: string }[] = [
  { ar: "لبن طازج", en: "Fresh milk", qty: "1", unitAr: "لتر", unitEn: "L" },
  { ar: "بيض", en: "Eggs", qty: "1", unitAr: "كرتونة", unitEn: "carton" },
  { ar: "عيش بلدي", en: "Baladi bread", qty: "10", unitAr: "قطعة", unitEn: "pcs" },
  { ar: "أرز مصري", en: "White rice", qty: "1", unitAr: "كجم", unitEn: "kg" },
  { ar: "مكرونة", en: "Pasta", qty: "2", unitAr: "عبوة", unitEn: "pack" },
  { ar: "زيت طهي", en: "Cooking oil", qty: "1", unitAr: "لتر", unitEn: "L" },
  { ar: "طماطم", en: "Tomatoes", qty: "1", unitAr: "كجم", unitEn: "kg" },
  { ar: "بصل", en: "Onions", qty: "1", unitAr: "كجم", unitEn: "kg" },
  { ar: "بطاطس", en: "Potatoes", qty: "1", unitAr: "كجم", unitEn: "kg" },
  { ar: "صدور دجاج", en: "Chicken breast", qty: "1", unitAr: "كجم", unitEn: "kg" },
  { ar: "جبنة بيضاء", en: "White cheese", qty: "500", unitAr: "جرام", unitEn: "g" },
  { ar: "ثوم", en: "Garlic", qty: "250", unitAr: "جرام", unitEn: "g" },
];

const SOURCE_BADGES: Record<Lang, Record<ShoppingNeedItem["source"], string>> = {
  ar: { manual: "يدوي", recipe: "وصفة", barcode: "باركود", pantry: "مخزون" },
  en: { manual: "Manual", recipe: "Recipe", barcode: "Barcode", pantry: "Pantry" },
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
    synced_to_pantry: false,
    created_at: new Date().toISOString(),
  };
}

export function formatShoppingListText(items: ShoppingNeedItem[], householdName?: string, lang: Lang = "ar"): string {
  const pending = items.filter((item) => !item.checked);
  const target = pending.length > 0 ? pending : items;
  const header =
    lang === "en"
      ? `Shopping list for ${householdName?.trim() ? householdName.trim() : "Home"} — FoodWise`
      : `قائمة مشتريات ${householdName?.trim() ? householdName.trim() : "البيت"} — FoodWise`;
  const lines = target.map((item, index) => {
    const qtyPart = item.quantity ? ` (${item.quantity}${item.unit_label ? ` ${item.unit_label}` : ""})` : "";
    const notePart = item.note ? ` — ${item.note}` : "";
    return `${index + 1}. ${item.name_ar}${qtyPart}${notePart}`;
  });
  return [header, ...lines].join("\n");
}

export function ShoppingListPanel({
  lang = "ar",
  token,
  items,
  householdName,
  guestDraftCount,
  autoSyncToPantry = true,
  onToggleAutoSync,
  onMergeGuestDraft,
  onAddItems,
  onToggleChecked,
  onRemoveItem,
  onClearChecked,
  onMoveToInventory,
  onShopInStore,
}: {
  lang?: Lang;
  token?: string | null;
  items: ShoppingNeedItem[];
  householdName: string;
  guestDraftCount: number;
  autoSyncToPantry?: boolean;
  onToggleAutoSync?: (enabled: boolean) => void;
  onMergeGuestDraft: () => void;
  onAddItems: (inputs: NewShoppingNeedInput[]) => void;
  onToggleChecked: (id: string) => void;
  onRemoveItem: (id: string) => void;
  onClearChecked: () => void;
  onMoveToInventory: (item: ShoppingNeedItem) => void;
  onShopInStore?: (itemName: string) => void;
}) {
  const t = COPY[lang];
  const isEn = lang === "en";
  const [chatInput, setChatInput] = useState("");
  const [statusNote, setStatusNote] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [qtyInput, setQtyInput] = useState("1");
  const [unitInput, setUnitInput] = useState("عبوة");
  const [noteInput, setNoteInput] = useState("");
  const [lastChipAdded, setLastChipAdded] = useState<string | null>(null);

  const pendingItems = items.filter((item) => !item.checked);
  const boughtItems = items.filter((item) => item.checked);
  const progressPct = items.length > 0 ? Math.round((boughtItems.length / items.length) * 100) : 0;

  const showNotice = (text: string, tone: "ok" | "warn" = "ok") => {
    setStatusNote({ tone, text });
  };

  const executeCommand = (rawText: string) => {
    const clean = rawText.trim();
    if (!clean) return;
    const action = parseShoppingConversationTurn(clean);
    if (!action) {
      showNotice(
        isEn ? "Could not parse item name. Example: 2 kg tomatoes and 1L milk." : "لم ألتقط اسم الصنف. مثال: 2 كيلو طماطم ولتر لبن.",
        "warn",
      );
      return;
    }

    if (action.kind === "read_list") {
      if (pendingItems.length === 0) {
        showNotice(
          boughtItems.length > 0
            ? isEn
              ? `All done (${boughtItems.length} bought).`
              : `اكتملت كل الأصناف (${boughtItems.length} جاهز للنقل للمخزون).`
            : isEn
              ? "Your list is currently empty."
              : "القائمة فارغة حاليًا.",
        );
      } else {
        const summary = pendingItems
          .map((item) => `${item.name_ar}${item.quantity ? ` (${item.quantity} ${item.unit_label})` : ""}`)
          .join(isEn ? ", " : "، ");
        showNotice(isEn ? `Remaining (${pendingItems.length}): ${summary}` : `المتبقي (${pendingItems.length}): ${summary}`);
      }
      return;
    }

    if (action.kind === "clear_checked") {
      if (boughtItems.length === 0) {
        showNotice(isEn ? "No bought items to clear." : "لا توجد أصناف مشتراة لمسحها.", "warn");
      } else {
        const count = boughtItems.length;
        onClearChecked();
        showNotice(isEn ? `Cleared ${count} bought items.` : `تم مسح ${count} أصناف مشتراة.`);
      }
      return;
    }

    if (action.kind === "mark_bought") {
      const matches = findMatchingShoppingItems(items, action.targets, true);
      if (matches.length === 0) {
        showNotice(
          isEn ? `Could not find "${action.targets.join(", ")}" in your list.` : `لم أجد «${action.targets.join("، ")}» في القائمة.`,
          "warn",
        );
      } else {
        for (const match of matches) onToggleChecked(match.id);
        showNotice(
          isEn
            ? `Marked bought: ${matches.map((m) => m.name_ar).join(", ")}.`
            : `تم الشراء: ${matches.map((m) => m.name_ar).join("، ")}.`,
        );
      }
      return;
    }

    if (action.kind === "remove_items") {
      const matches = findMatchingShoppingItems(items, action.targets, false);
      if (matches.length === 0) {
        showNotice(
          isEn ? `Could not find "${action.targets.join(", ")}" in your list.` : `لم أجد «${action.targets.join("، ")}» في القائمة.`,
          "warn",
        );
      } else {
        for (const match of matches) onRemoveItem(match.id);
        showNotice(
          isEn
            ? `Removed: ${matches.map((m) => m.name_ar).join(", ")}.`
            : `تم حذف: ${matches.map((m) => m.name_ar).join("، ")}.`,
        );
      }
      return;
    }

    onAddItems(action.items);
    const addedSummary = action.items
      .map((item) => `${item.name_ar}${item.quantity ? ` (${item.quantity} ${item.unit_label ?? (isEn ? "pack" : "عبوة")})` : ""}`)
      .join(isEn ? ", " : "، ");
    showNotice(isEn ? `Added: ${addedSummary}.` : `تمت الإضافة: ${addedSummary}.`);
  };

  const voice = useArabicVoiceInput((transcript) => {
    setChatInput("");
    executeCommand(transcript);
  }, token);

  const handleChatSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!chatInput.trim()) return;
    const text = chatInput.trim();
    setChatInput("");
    executeCommand(text);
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
    showNotice(isEn ? "Item added." : "تمت إضافة الصنف.");
  };

  const handleQuickChip = (staple: (typeof QUICK_GROCERY_STAPLES)[number]) => {
    const label = isEn ? staple.en : staple.ar;
    onAddItems([
      {
        name_ar: label,
        quantity: staple.qty,
        unit_label: isEn ? staple.unitEn : staple.unitAr,
        source: "manual",
      },
    ]);
    setLastChipAdded(staple.ar);
    window.setTimeout(() => {
      setLastChipAdded((current) => (current === staple.ar ? null : current));
    }, 1000);
  };

  const copyToClipboard = async () => {
    if (items.length === 0) return;
    const text = formatShoppingListText(items, householdName, lang);
    try {
      await navigator.clipboard.writeText(text);
      showNotice(isEn ? "Shopping list copied to clipboard." : "تم نسخ القائمة للحافظة.");
    } catch {
      showNotice(isEn ? "Auto-copy blocked; use Share via WhatsApp." : "تعذر النسخ التلقائي؛ يمكنك المشاركة عبر واتساب.", "warn");
    }
  };

  const whatsappHref =
    items.length > 0
      ? `https://wa.me/?text=${encodeURIComponent(formatShoppingListText(items, householdName, lang))}`
      : "#";

  return (
    <div className="fw-enter mx-auto w-full max-w-4xl space-y-6">
      {guestDraftCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand/25 bg-brand-soft px-5 py-3.5 text-sm">
          <span className="font-medium">
            {isEn
              ? `You have ${guestDraftCount} item(s) in your guest draft.`
              : `لديك ${guestDraftCount} صنف في مسودة الزائر.`}
          </span>
          <button
            type="button"
            onClick={onMergeGuestDraft}
            className="min-h-9 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
          >
            {isEn ? "Merge into household list" : "دمج مع قائمة الأسرة"}
          </button>
        </div>
      )}

      <section className="fw-card space-y-5 p-5 sm:p-7">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-xl font-extrabold text-ink sm:text-2xl">{t.shoppingTitle}</h2>
            <p className="text-sm text-muted">{t.shoppingSubtitle}</p>
          </div>
          {items.length > 0 && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void copyToClipboard()}
                className="inline-flex min-h-10 items-center gap-1.5 rounded-xl border bg-surface px-3.5 text-xs font-bold text-ink hover:bg-surface-subtle"
              >
                <CopyIcon className="h-4 w-4" />
                <span>{t.copy}</span>
              </button>
              <a
                href={whatsappHref}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-10 items-center gap-1.5 rounded-xl bg-safe px-3.5 text-xs font-bold text-white hover:opacity-95"
              >
                <ShareIcon className="h-4 w-4" />
                <span>{t.share}</span>
              </a>
            </div>
          )}
        </div>

        {/* Auto-Sync to Pantry Toggle */}
        {onToggleAutoSync && (
          <label className="flex cursor-pointer items-center justify-between gap-3 rounded-2xl border border-safe/25 bg-safe-soft/55 px-4 py-2.5 text-xs font-bold text-ink">
            <span className="flex items-center gap-2">
              <CheckCircleIcon className="h-4 w-4 shrink-0 text-safe" />
              <span>{t.autoSyncLabel}</span>
            </span>
            <input
              type="checkbox"
              checked={autoSyncToPantry}
              onChange={(e) => onToggleAutoSync(e.target.checked)}
              className="h-4 w-4 accent-safe"
            />
          </label>
        )}

        {/* Warm brand-tinted wrapper around unified input bar with inline mic */}
        <div className="rounded-2xl border border-brand/25 bg-brand-soft/50 p-2">
          <form onSubmit={handleChatSubmit} className="fw-search-shell flex items-center gap-1.5 rounded-xl p-1">
            <input
              className="fw-bare-input min-h-10 min-w-0 flex-1 px-3 text-sm text-ink placeholder:text-muted/80 sm:text-base"
              placeholder={t.shoppingPlaceholder}
              value={(voice.listening || voice.transcribing) && voice.interimText ? voice.interimText : chatInput}
              readOnly={voice.listening || voice.transcribing}
              onChange={(event) => setChatInput(event.target.value)}
            />
            <InlineVoiceMicButton
              lang={lang}
              listening={voice.listening}
              transcribing={voice.transcribing}
              onClick={voice.toggleListening}
            />
            <button
              type="submit"
              disabled={!chatInput.trim() || voice.listening || voice.transcribing}
              className="min-h-10 shrink-0 rounded-lg bg-brand px-5 text-sm font-bold text-white shadow-xs hover:bg-brand-hover disabled:opacity-40"
            >
              {t.add}
            </button>
          </form>
        </div>

        {voice.voiceError && (
          <p className="rounded-xl border border-danger/25 bg-danger-soft px-4 py-2.5 text-xs font-semibold text-danger">
            {voice.voiceError}
          </p>
        )}

        {statusNote && (
          <p
            className={`rounded-xl border px-4 py-2.5 text-xs font-semibold ${
              statusNote.tone === "warn"
                ? "border-brand/25 bg-brand-soft text-brand"
                : "border-safe/25 bg-safe-soft text-safe"
            }`}
          >
            {statusNote.text}
          </p>
        )}

        {items.length > 0 && (
          <div
            className={`space-y-2 rounded-2xl p-4 ${
              progressPct === 100
                ? "fw-celebrate border border-safe/30 bg-safe-soft"
                : "bg-surface-subtle/80"
            }`}
          >
            <div className="flex items-center justify-between text-xs font-bold">
              <span className={progressPct === 100 ? "text-safe" : "text-ink"}>
                {progressPct === 100
                  ? isEn
                    ? `Shopping list complete (${items.length} items)`
                    : `اكتملت قائمة مشترياتك (${items.length} أصناف)`
                  : isEn
                    ? `${boughtItems.length} of ${items.length} bought`
                    : `تم شراء ${boughtItems.length} من ${items.length}`}
              </span>
              <span className={progressPct === 100 ? "text-safe" : "text-brand"}>{progressPct}%</span>
            </div>
            <div className="h-2.5 w-full overflow-hidden rounded-full bg-white">
              <div
                className={`h-full rounded-full transition-all duration-300 ${progressPct === 100 ? "bg-safe" : "bg-brand"}`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>
        )}

        <div className="flex flex-wrap gap-2">
          {QUICK_GROCERY_STAPLES.map((staple) => {
            const justAdded = lastChipAdded === staple.ar;
            const label = isEn ? staple.en : staple.ar;
            return (
              <button
                key={staple.ar}
                type="button"
                onClick={() => handleQuickChip(staple)}
                className={`rounded-full border px-3.5 py-1.5 text-xs font-semibold ${
                  justAdded
                    ? "border-safe bg-safe-soft text-safe"
                    : "border-brand/20 bg-brand-soft/50 text-ink hover:border-brand hover:bg-brand hover:text-white"
                }`}
              >
                {justAdded ? (isEn ? `Added: ${label}` : `تم: ${label}`) : label}
              </button>
            );
          })}
        </div>

        <details className="rounded-xl border bg-canvas/50 px-4 py-2.5">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-bold text-muted hover:text-ink">
            <PlusIcon className="h-3.5 w-3.5" />
            <span>{isEn ? "Add with quantity & unit details" : "إضافة بتفاصيل الكمية والوحدة"}</span>
          </summary>
          <form onSubmit={handleManualAdd} className="mt-3 space-y-3">
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-[minmax(0,1fr)_6.5rem_8.5rem]">
              <input
                required
                maxLength={120}
                placeholder={isEn ? "Item name" : "اسم الصنف"}
                className="min-h-11 rounded-xl border bg-white px-3.5 text-sm"
                value={nameInput}
                onChange={(event) => setNameInput(event.target.value)}
              />
              <input
                type="text"
                inputMode="decimal"
                maxLength={16}
                placeholder={isEn ? "Qty" : "الكمية"}
                className="min-h-11 rounded-xl border bg-white px-3 text-center text-sm font-semibold"
                value={qtyInput}
                onChange={(event) => setQtyInput(event.target.value)}
              />
              <select
                aria-label={isEn ? "Unit" : "وحدة الشراء"}
                className="min-h-11 rounded-xl border bg-white px-3 text-sm font-medium"
                value={unitInput}
                onChange={(event) => setUnitInput(event.target.value)}
              >
                {SHOPPING_UNITS.map((unit) => (
                  <option key={unit.ar} value={isEn ? unit.en : unit.ar}>
                    {isEn ? unit.en : unit.ar}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex flex-col gap-2.5 sm:flex-row">
              <input
                maxLength={140}
                placeholder={isEn ? "Note (optional)" : "ملاحظة (اختياري)"}
                className="min-h-11 min-w-0 flex-1 rounded-xl border bg-white px-3.5 text-sm"
                value={noteInput}
                onChange={(event) => setNoteInput(event.target.value)}
              />
              <button
                type="submit"
                disabled={!nameInput.trim()}
                className="min-h-11 rounded-xl bg-brand px-5 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
              >
                {t.add}
              </button>
            </div>
          </form>
        </details>
      </section>

      <section className="space-y-3">
        <div className="flex items-center justify-between px-1">
          <h3 className="text-base font-extrabold text-ink">
            {isEn ? `To buy (${pendingItems.length})` : `مطلوب شراؤه (${pendingItems.length})`}
          </h3>
          {boughtItems.length > 0 && (
            <button
              type="button"
              onClick={onClearChecked}
              className="text-xs font-bold text-danger hover:underline"
            >
              {isEn ? `Clear bought (${boughtItems.length})` : `مسح المشتريات المكتملة (${boughtItems.length})`}
            </button>
          )}
        </div>

        {items.length === 0 && (
          <div className="fw-card p-10 text-center">
            <p className="text-sm font-semibold text-ink">{isEn ? "Your list is empty" : "قائمتك فارغة حاليًا"}</p>
            <p className="mt-1 text-xs text-muted">
              {isEn ? "Pick a staple above or type what you need." : "اختر من الأساسيات أعلاه أو اكتب احتياجاتك في الشريط."}
            </p>
          </div>
        )}

        <div className="space-y-2.5">
          {pendingItems.map((item) => (
            <article
              key={item.id}
              className="fw-card flex flex-wrap items-center justify-between gap-3 px-4 py-3.5 sm:px-5"
            >
              <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-3">
                <input
                  type="checkbox"
                  checked={item.checked}
                  onChange={() => onToggleChecked(item.id)}
                  className="h-4.5 w-4.5 rounded accent-brand"
                />
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-bold text-ink sm:text-base">{item.name_ar}</span>
                    {item.quantity && (
                      <span className="rounded-full bg-surface-subtle px-2.5 py-0.5 text-xs font-semibold text-ink">
                        {item.quantity} {item.unit_label}
                      </span>
                    )}
                    <span className="rounded-full bg-canvas px-2 py-0.5 text-[11px] font-medium text-muted">
                      {SOURCE_BADGES[lang][item.source]}
                    </span>
                  </div>
                  {item.note && <p className="mt-0.5 text-xs text-muted">{item.note}</p>}
                </div>
              </label>
              <div className="flex flex-wrap items-center gap-2">
                {onShopInStore && (
                  <button
                    type="button"
                    onClick={() => onShopInStore(item.name_ar)}
                    className="inline-flex min-h-9 items-center gap-1 rounded-xl border border-brand/30 bg-brand-soft px-3 text-xs font-bold text-brand hover:bg-brand hover:text-white"
                  >
                    <StoreIcon className="h-3.5 w-3.5" />
                    <span>{t.shopInStore}</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onToggleChecked(item.id)}
                  className="min-h-9 rounded-xl border border-safe/30 bg-safe-soft px-3 text-xs font-bold text-safe hover:bg-safe hover:text-white"
                >
                  {isEn ? "Bought" : "تم الشراء"}
                </button>
                <button
                  type="button"
                  aria-label={isEn ? `Remove ${item.name_ar}` : `حذف ${item.name_ar}`}
                  onClick={() => onRemoveItem(item.id)}
                  className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:border-danger hover:bg-danger-soft hover:text-danger"
                >
                  <TrashIcon className="h-4 w-4" />
                </button>
              </div>
            </article>
          ))}
        </div>

        {boughtItems.length > 0 && (
          <div className="space-y-2.5 pt-3">
            <h4 className="px-1 text-xs font-bold text-muted">
              {isEn ? `Bought (${boughtItems.length})` : `تم شراؤه (${boughtItems.length})`}
            </h4>
            {boughtItems.map((item) => (
              <article
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-dashed bg-white/70 px-4 py-3 sm:px-5"
              >
                <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-3">
                  <input
                    type="checkbox"
                    checked={item.checked}
                    onChange={() => onToggleChecked(item.id)}
                    className="h-4.5 w-4.5 accent-safe"
                  />
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-muted line-through">{item.name_ar}</span>
                    {item.quantity && (
                      <span className="text-xs text-muted">
                        ({item.quantity} {item.unit_label})
                      </span>
                    )}
                    {item.synced_to_pantry && (
                      <span className="rounded-full bg-safe-soft px-2 py-0.5 text-[10px] font-bold text-safe">
                        {isEn ? "In Pantry" : "في مخزونك"}
                      </span>
                    )}
                  </div>
                </label>
                <div className="flex items-center gap-2">
                  {!item.synced_to_pantry && (
                    <button
                      type="button"
                      onClick={() => onMoveToInventory(item)}
                      className="min-h-9 rounded-xl bg-brand px-3.5 text-xs font-bold text-white hover:bg-brand-hover"
                    >
                      {isEn ? "Move to Pantry" : "نقل لمخزوني"}
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label={isEn ? `Remove ${item.name_ar}` : `حذف ${item.name_ar}`}
                    onClick={() => onRemoveItem(item.id)}
                    className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:text-danger"
                  >
                    <TrashIcon className="h-4 w-4" />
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
