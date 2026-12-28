import { useState, type FormEvent } from "react";
import {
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

const QUICK_GROCERY_STAPLES: { name: string; qty: string; unit: string }[] = [
  { name: "لبن طازج", qty: "1", unit: "لتر" },
  { name: "بيض", qty: "1", unit: "كرتونة" },
  { name: "عيش بلدي", qty: "10", unit: "قطعة" },
  { name: "أرز مصري", qty: "1", unit: "كجم" },
  { name: "مكرونة", qty: "2", unit: "عبوة" },
  { name: "زيت طهي", qty: "1", unit: "لتر" },
  { name: "طماطم", qty: "1", unit: "كجم" },
  { name: "بصل", qty: "1", unit: "كجم" },
  { name: "بطاطس", qty: "1", unit: "كجم" },
  { name: "صدور دجاج", qty: "1", unit: "كجم" },
  { name: "جبنة بيضاء", qty: "500", unit: "جرام" },
  { name: "ثوم", qty: "250", unit: "جرام" },
];

const SOURCE_BADGES: Record<ShoppingNeedItem["source"], string> = {
  manual: "يدوي",
  recipe: "وصفة",
  barcode: "باركود",
  pantry: "مخزون",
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
  const header = `قائمة مشتريات ${householdName?.trim() ? householdName.trim() : "البيت"} — FoodWise`;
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
  onMergeGuestDraft: () => void;
  onAddItems: (inputs: NewShoppingNeedInput[]) => void;
  onToggleChecked: (id: string) => void;
  onRemoveItem: (id: string) => void;
  onClearChecked: () => void;
  onMoveToInventory: (item: ShoppingNeedItem) => void;
  onShopInStore?: (itemName: string) => void;
}) {
  const t = COPY[lang];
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
      showNotice("لم ألتقط اسم الصنف. مثال: 2 كيلو طماطم ولتر لبن.", "warn");
      return;
    }

    if (action.kind === "read_list") {
      if (pendingItems.length === 0) {
        showNotice(
          boughtItems.length > 0
            ? `اكتملت كل الأصناف (${boughtItems.length} جاهز للنقل للمخزون).`
            : "القائمة فارغة حاليًا.",
        );
      } else {
        const summary = pendingItems
          .map((item) => `${item.name_ar}${item.quantity ? ` (${item.quantity} ${item.unit_label})` : ""}`)
          .join("، ");
        showNotice(`المتبقي (${pendingItems.length}): ${summary}`);
      }
      return;
    }

    if (action.kind === "clear_checked") {
      if (boughtItems.length === 0) {
        showNotice("لا توجد أصناف مشتراة لمسحها.", "warn");
      } else {
        const count = boughtItems.length;
        onClearChecked();
        showNotice(`تم مسح ${count} أصناف مشتراة.`);
      }
      return;
    }

    if (action.kind === "mark_bought") {
      const matches = findMatchingShoppingItems(items, action.targets, true);
      if (matches.length === 0) {
        showNotice(`لم أجد «${action.targets.join("، ")}» في القائمة.`, "warn");
      } else {
        for (const match of matches) onToggleChecked(match.id);
        showNotice(`تم الشراء: ${matches.map((m) => m.name_ar).join("، ")}.`);
      }
      return;
    }

    if (action.kind === "remove_items") {
      const matches = findMatchingShoppingItems(items, action.targets, false);
      if (matches.length === 0) {
        showNotice(`لم أجد «${action.targets.join("، ")}» في القائمة.`, "warn");
      } else {
        for (const match of matches) onRemoveItem(match.id);
        showNotice(`تم حذف: ${matches.map((m) => m.name_ar).join("، ")}.`);
      }
      return;
    }

    onAddItems(action.items);
    const addedSummary = action.items
      .map((item) => `${item.name_ar}${item.quantity ? ` (${item.quantity} ${item.unit_label ?? "عبوة"})` : ""}`)
      .join("، ");
    showNotice(`تمت الإضافة: ${addedSummary}.`);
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
    showNotice("تمت إضافة الصنف.");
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
    }, 1000);
  };

  const copyToClipboard = async () => {
    if (items.length === 0) return;
    const text = formatShoppingListText(items, householdName);
    try {
      await navigator.clipboard.writeText(text);
      showNotice("تم نسخ القائمة للحافظة.");
    } catch {
      showNotice("تعذر النسخ التلقائي؛ يمكنك المشاركة عبر واتساب.", "warn");
    }
  };

  const whatsappHref =
    items.length > 0
      ? `https://wa.me/?text=${encodeURIComponent(formatShoppingListText(items, householdName))}`
      : "#";

  return (
    <div className="fw-enter mx-auto w-full max-w-4xl space-y-6">
      {guestDraftCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand/25 bg-brand-soft px-5 py-3.5 text-sm">
          <span className="font-medium">لديك {guestDraftCount} صنف في مسودة الزائر.</span>
          <button
            type="button"
            onClick={onMergeGuestDraft}
            className="min-h-9 rounded-xl bg-brand px-4 text-xs font-bold text-white hover:bg-brand-hover"
          >
            دمج مع قائمة الأسرة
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
                <span>نسخ</span>
              </button>
              <a
                href={whatsappHref}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-10 items-center gap-1.5 rounded-xl bg-safe px-3.5 text-xs font-bold text-white hover:opacity-95"
              >
                <ShareIcon className="h-4 w-4" />
                <span>مشاركة</span>
              </a>
            </div>
          )}
        </div>

        {/* Warm brand-tinted wrapper around unified input bar with inline mic */}
        <div className="rounded-2xl border border-brand/25 bg-brand-soft/50 p-2">
          <form
            onSubmit={handleChatSubmit}
            className="fw-search-shell flex items-center gap-1.5 rounded-xl p-1"
          >
            <input
              className="fw-bare-input min-h-10 min-w-0 flex-1 px-3 text-sm text-ink placeholder:text-muted/80 sm:text-base"
              placeholder="أضف صنفًا أو تحدث بطلباتك..."
              value={(voice.listening || voice.transcribing) && voice.interimText ? voice.interimText : chatInput}
              readOnly={voice.listening || voice.transcribing}
              onChange={(event) => setChatInput(event.target.value)}
            />
            <InlineVoiceMicButton
              listening={voice.listening}
              transcribing={voice.transcribing}
              onClick={voice.toggleListening}
            />
            <button
              type="submit"
              disabled={!chatInput.trim() || voice.listening || voice.transcribing}
              className="min-h-10 shrink-0 rounded-lg bg-brand px-5 text-sm font-bold text-white shadow-xs hover:bg-brand-hover disabled:opacity-40"
            >
              إضافة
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
                  ? `اكتملت قائمة مشترياتك (${items.length} أصناف)`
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
            const justAdded = lastChipAdded === staple.name;
            return (
              <button
                key={staple.name}
                type="button"
                onClick={() => handleQuickChip(staple)}
                className={`rounded-full border px-3.5 py-1.5 text-xs font-semibold ${
                  justAdded
                    ? "border-safe bg-safe-soft text-safe"
                    : "border-brand/20 bg-brand-soft/50 text-ink hover:border-brand hover:bg-brand hover:text-white"
                }`}
              >
                {justAdded ? `تم: ${staple.name}` : staple.name}
              </button>
            );
          })}
        </div>

        <details className="rounded-xl border bg-canvas/50 px-4 py-2.5">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-bold text-muted hover:text-ink">
            <PlusIcon className="h-3.5 w-3.5" />
            <span>إضافة بتفاصيل الكمية والوحدة</span>
          </summary>
          <form onSubmit={handleManualAdd} className="mt-3 space-y-3">
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-[minmax(0,1fr)_6.5rem_8.5rem]">
              <input
                required
                maxLength={120}
                placeholder="اسم الصنف"
                className="min-h-11 rounded-xl border bg-white px-3.5 text-sm"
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
            <div className="flex flex-col gap-2.5 sm:flex-row">
              <input
                maxLength={140}
                placeholder="ملاحظة (اختياري)"
                className="min-h-11 min-w-0 flex-1 rounded-xl border bg-white px-3.5 text-sm"
                value={noteInput}
                onChange={(event) => setNoteInput(event.target.value)}
              />
              <button
                type="submit"
                disabled={!nameInput.trim()}
                className="min-h-11 rounded-xl bg-brand px-5 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-40"
              >
                إضافة
              </button>
            </div>
          </form>
        </details>
      </section>

      <section className="space-y-3">
        <div className="flex items-center justify-between px-1">
          <h3 className="text-base font-extrabold text-ink">مطلوب شراؤه ({pendingItems.length})</h3>
          {boughtItems.length > 0 && (
            <button
              type="button"
              onClick={onClearChecked}
              className="text-xs font-bold text-danger hover:underline"
            >
              مسح المشتريات المكتملة ({boughtItems.length})
            </button>
          )}
        </div>

        {items.length === 0 && (
          <div className="fw-card p-10 text-center">
            <p className="text-sm font-semibold text-ink">قائمتك فارغة حاليًا</p>
            <p className="mt-1 text-xs text-muted">اختر من الأساسيات أعلاه أو اكتب احتياجاتك في الشريط.</p>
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
                      {SOURCE_BADGES[item.source]}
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
                  {lang === "ar" ? "تم الشراء" : "Bought"}
                </button>
                <button
                  type="button"
                  aria-label={`حذف ${item.name_ar}`}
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
            <h4 className="px-1 text-xs font-bold text-muted">تم شراؤه ({boughtItems.length})</h4>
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
                  <div className="min-w-0">
                    <span className="text-sm font-medium text-muted line-through">{item.name_ar}</span>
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
                    className="min-h-9 rounded-xl bg-brand px-3.5 text-xs font-bold text-white hover:bg-brand-hover"
                  >
                    نقل لمخزوني
                  </button>
                  <button
                    type="button"
                    aria-label={`حذف ${item.name_ar}`}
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
