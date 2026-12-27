import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { NewShoppingNeedInput, ShoppingNeedItem } from "../ShoppingListPanel";

const PREFERRED_AUDIO_MIMES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/ogg;codecs=opus",
  "audio/mp4",
];

function pickSupportedAudioMime(): string {
  if (typeof window === "undefined" || typeof MediaRecorder === "undefined") {
    return "audio/webm";
  }
  for (const candidate of PREFERRED_AUDIO_MIMES) {
    if (typeof MediaRecorder.isTypeSupported === "function" && MediaRecorder.isTypeSupported(candidate)) {
      return candidate;
    }
  }
  return "";
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const base64 = result.includes(",") ? result.split(",", 2)[1] : result;
      if (!base64) {
        reject(new Error("Empty audio recording"));
        return;
      }
      resolve(base64);
    };
    reader.onerror = () => reject(new Error("Failed to read audio blob"));
    reader.readAsDataURL(blob);
  });
}

export function isVoiceRecognitionSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof navigator !== "undefined" &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== "undefined"
  );
}

export function isSpeechSynthesisSupported(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

export function speakArabicText(text: string, onEnd?: () => void): boolean {
  if (!isSpeechSynthesisSupported()) return false;
  window.speechSynthesis.cancel();
  const clean = text.replace(/[🛡️⚡🍲🛒✓↗📋📲🎉🧺🗣️🤖✨⚖️]/g, "").trim();
  if (!clean) return false;
  const utterance = new SpeechSynthesisUtterance(clean);
  utterance.lang = "ar-EG";
  utterance.rate = 1.0;
  const voices = window.speechSynthesis.getVoices();
  const arabicVoice =
    voices.find((v) => v.lang.toLowerCase().startsWith("ar-eg")) ??
    voices.find((v) => v.lang.toLowerCase().startsWith("ar"));
  if (arabicVoice) utterance.voice = arabicVoice;
  utterance.onend = () => onEnd?.();
  utterance.onerror = () => onEnd?.();
  window.speechSynthesis.speak(utterance);
  return true;
}

export function stopSpeakingArabic(): void {
  if (isSpeechSynthesisSupported()) {
    window.speechSynthesis.cancel();
  }
}

export function useArabicVoiceInput(
  onFinalTranscript: (transcript: string) => void,
  token?: string | null,
) {
  const [listening, setListening] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [interimText, setInterimText] = useState("");
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<number | null>(null);
  const callbackRef = useRef(onFinalTranscript);
  callbackRef.current = onFinalTranscript;
  const tokenRef = useRef(token);
  tokenRef.current = token;

  const cleanupMedia = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      for (const track of streamRef.current.getTracks()) {
        track.stop();
      }
      streamRef.current = null;
    }
    recorderRef.current = null;
  }, []);

  useEffect(() => {
    return () => {
      if (recorderRef.current && recorderRef.current.state !== "inactive") {
        try {
          recorderRef.current.stop();
        } catch {
          /* ignore unmount stop error */
        }
      }
      cleanupMedia();
    };
  }, [cleanupMedia]);

  const toggleListening = useCallback(async () => {
    setVoiceError(null);
    if (transcribing) return;

    if (listening && recorderRef.current) {
      if (recorderRef.current.state !== "inactive") {
        recorderRef.current.stop();
      }
      setListening(false);
      return;
    }

    if (!isVoiceRecognitionSupported()) {
      setVoiceError("المتصفح الحالي لا يدعم تسجيل الصوت من الميكروفون.");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;

      const mimePref = pickSupportedAudioMime();
      const recorder = mimePref ? new MediaRecorder(stream, { mimeType: mimePref }) : new MediaRecorder(stream);
      const chunks: BlobPart[] = [];

      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
          chunks.push(event.data);
        }
      };

      recorder.onstop = async () => {
        const effectiveMime = recorder.mimeType || mimePref || "audio/webm";
        cleanupMedia();
        setListening(false);

        const blob = new Blob(chunks, { type: effectiveMime });
        if (blob.size < 200) {
          setInterimText("");
          setVoiceError("التسجيل قصير جدًا. اضغط على الميكروفون، تحدث بوضوح، ثم اضغط مرة أخرى للإرسال.");
          return;
        }

        setTranscribing(true);
        setInterimText("⏳ جاري تحويل صوتك إلى نص عربي…");
        try {
          const base64Audio = await blobToBase64(blob);
          const res = await api.transcribeVoice(base64Audio, effectiveMime, tokenRef.current);
          const cleaned = res.transcript.trim();
          setInterimText("");
          if (!cleaned) {
            setVoiceError("لم أسمع كلامًا واضحًا في التسجيل. قرّب الميكروفون وحاول مرة أخرى.");
            return;
          }
          callbackRef.current(cleaned);
        } catch (err) {
          setInterimText("");
          if (err instanceof ApiError && err.status === 429) {
            setVoiceError("طلبات صوتية كثيرة خلال دقيقة واحدة. انتظر ثواني وحاول مرة أخرى.");
          } else {
            setVoiceError("تعذر تحويل التسجيل الصوتي حاليًا. تأكد من اتصال السيرفر المحلي وحاول مرة أخرى.");
          }
        } finally {
          setTranscribing(false);
        }
      };

      recorderRef.current = recorder;
      recorder.start();
      setListening(true);
      let seconds = 0;
      setInterimText("🎙️ تحدث الآن… (0:00) — اضغط الزر الأحمر عند الانتهاء");
      timerRef.current = window.setInterval(() => {
        seconds += 1;
        const secLabel = String(seconds % 60).padStart(2, "0");
        setInterimText(`🎙️ تحدث الآن… (0:${secLabel}) — اضغط الزر الأحمر عند الانتهاء`);
        if (seconds >= 20 && recorderRef.current && recorderRef.current.state !== "inactive") {
          recorderRef.current.stop();
        }
      }, 1000);
    } catch (err) {
      cleanupMedia();
      setListening(false);
      setInterimText("");
      const errName = err instanceof DOMException ? err.name : "";
      if (errName === "NotAllowedError" || errName === "PermissionDeniedError") {
        setVoiceError("تم حظر إذن الميكروفون. اسمح للمتصفح باستخدام الميكروفون من شريط العنوان ثم حاول مرة أخرى.");
      } else if (errName === "NotFoundError" || errName === "DevicesNotFoundError") {
        setVoiceError("لم يتم العثور على ميكروفون متصل بجهازك.");
      } else if (errName === "NotReadableError" || errName === "TrackStartError") {
        setVoiceError("الميكروفون مشغول حاليًا بتطبيق آخر. أغلقه ثم حاول مرة أخرى.");
      } else {
        setVoiceError("تعذر فتح الميكروفون في المتصفح. تحقق من توصيله وإذن الوصول.");
      }
    }
  }, [cleanupMedia, listening, transcribing]);

  return {
    supported: isVoiceRecognitionSupported(),
    listening,
    transcribing,
    interimText,
    voiceError,
    clearVoiceError: () => setVoiceError(null),
    toggleListening: () => void toggleListening(),
  };
}

// ---------------------------------------------------------------------------
// Deterministic Egyptian & MSA Arabic Conversational Shopping Parser
// (Zero LLM math — pure deterministic parsing)
// ---------------------------------------------------------------------------

const ARABIC_DIGIT_MAP: Record<string, string> = {
  "٠": "0",
  "١": "1",
  "٢": "2",
  "٣": "3",
  "٤": "4",
  "٥": "5",
  "٦": "6",
  "٧": "7",
  "٨": "8",
  "٩": "9",
  "٫": ".",
};

function normalizeDigits(input: string): string {
  return input.replace(/[٠-٩٫]/g, (ch) => ARABIC_DIGIT_MAP[ch] ?? ch);
}

export function normalizeArabicLookup(input: string): string {
  return normalizeDigits(input)
    .toLowerCase()
    .replace(/[\u064B-\u065F\u0670]/g, "")
    .replace(/[أإآ]/g, "ا")
    .replace(/ة/g, "ه")
    .replace(/ى/g, "ي")
    .replace(/^ال/, "")
    .replace(/\s+ال/g, " ")
    .trim();
}

const WORD_NUMBERS: Record<string, string> = {
  واحد: "1",
  واحده: "1",
  نص: "0.5",
  نصف: "0.5",
  ربع: "0.25",
  تلت: "0.33",
  ثلث: "0.33",
  اتنين: "2",
  اثنين: "2",
  تلات: "3",
  تلاته: "3",
  ثلاث: "3",
  ثلاثه: "3",
  اربع: "4",
  اربعه: "4",
  خمس: "5",
  خمسه: "5",
  ست: "6",
  سته: "6",
  سبع: "7",
  سبعه: "7",
  تمن: "8",
  تمانيه: "8",
  ثمانيه: "8",
  تسع: "9",
  تسعه: "9",
  عشر: "10",
  عشره: "10",
};

const UNIT_SYNONYMS: { patterns: string[]; canonical: string; dualQty?: string }[] = [
  { patterns: ["كيلو جرام", "كيلوجرام", "كيلو", "كجم"], canonical: "كجم" },
  { patterns: ["كيلوين"], canonical: "كجم", dualQty: "2" },
  { patterns: ["جرام", "جم", "غرام"], canonical: "جرام" },
  { patterns: ["لترين"], canonical: "لتر", dualQty: "2" },
  { patterns: ["لتر", "رتل"], canonical: "لتر" },
  { patterns: ["ملليلتر", "مللي", "مل"], canonical: "ملليلتر" },
  { patterns: ["كرتونه", "كرتونة", "طبق بيض", "طبق"], canonical: "كرتونة" },
  { patterns: ["علبتين", "عبوتين", "كيسين", "ازازتين"], canonical: "عبوة", dualQty: "2" },
  { patterns: ["عبوه", "عبوة", "علبه", "علبة", "كيس", "باكو", "برطمان", "ازازه", "زجاجه", "زجاجة"], canonical: "عبوة" },
  { patterns: ["ربطتين", "حزمتين"], canonical: "ربطة", dualQty: "2" },
  { patterns: ["ربطه", "ربطة", "حزمه", "حزمة"], canonical: "ربطة" },
  { patterns: ["رغيفين", "قطعتين"], canonical: "قطعة", dualQty: "2" },
  { patterns: ["قطعه", "قطعة", "رغيف", "ارغفه", "حبه", "حبة", "ثمره"], canonical: "قطعة" },
];

const NON_CONJUNCTION_WAW_PREFIXES = ["ورق", "وراك", "ويكا", "وجب", "وصف", "وسط", "ورد"];

function splitShoppingSegments(rawBody: string): string[] {
  const prepared = normalizeDigits(rawBody)
    .replace(/[،,;+\n]+/g, " | ")
    .replace(/\s+(?:ثم|وكمان|كمان|وبرضه|برضه|ومعاهم|وبعدين)\s+/g, " | ")
    .replace(/\s+و\s+/g, " | ")
    .replace(
      /\s+و(?=(?:\d|نص|نصف|ربع|اتنين|اثنين|تلات|ثلاث|اربع|خمس|ست|عشر|كيلو|لتر|جرام|علب|عبو|كيس|كرتون|ربط|ازاز|رغيف|لبن|حليب|بيض|طماطم|بصل|بطاطس|عيش|خبز|ارز|رز|زيت|سكر|شاي|بن|قهوه|جبن|فراخ|دجاج|لحم|مكرون|دقيق|ثوم|توم|خيار|ليمون|فلفل|موز|تفاح))/g,
      (match, offset, full: string) => {
        const tail = full.slice(offset + match.length - 1, offset + match.length + 5);
        const normTail = normalizeArabicLookup(tail);
        if (NON_CONJUNCTION_WAW_PREFIXES.some((prefix) => normTail.startsWith(prefix))) {
          return match;
        }
        return " | ";
      },
    );

  return prepared
    .split("|")
    .map((part) => part.trim())
    .filter((part) => part.length > 0);
}

export function parseSingleShoppingSegment(segment: string): NewShoppingNeedInput | null {
  let working = normalizeDigits(segment)
    .replace(/^(?:من فضلك|لو سمحت|ياريت|ممكن)\s+/i, "")
    .replace(/\s+(?:في القائمه|في القائمة|لقائمه المشتريات|لقائمة المشتريات|للمشتريات|عندي)$/i, "")
    .trim();
  if (!working) return null;

  let quantity = "1";
  let unitLabel = "عبوة";
  let unitExplicit = false;

  // Compound Egyptian expressions: "كيلو ونص طماطم" / "لتر ونص لبن" / "كيلو الا ربع لحمة"
  const compoundMatch = working.match(/^(كيلو|لتر)\s+(ونص|ونصف|الا ربع|إلا ربع)\s+(.+)$/);
  if (compoundMatch) {
    unitLabel = compoundMatch[1] === "كيلو" ? "كجم" : "لتر";
    quantity = compoundMatch[2].includes("ربع") ? "0.75" : "1.5";
    unitExplicit = true;
    working = compoundMatch[3].trim();
  } else {
    // Leading numeric quantity: "2 كيلو طماطم" or "0.5 كجم جبنة" or "3 لبن"
    const leadingNum = working.match(/^(\d+(?:\.\d+)?)\s+(.+)$/);
    if (leadingNum) {
      quantity = leadingNum[1];
      working = leadingNum[2].trim();
    } else {
      // Leading spoken number word: "اتنين كيلو طماطم" / "نص كيلو جبنة"
      const tokens = working.split(/\s+/);
      const firstNorm = normalizeArabicLookup(tokens[0] ?? "");
      if (firstNorm in WORD_NUMBERS && tokens.length > 1) {
        quantity = WORD_NUMBERS[firstNorm];
        working = tokens.slice(1).join(" ").trim();
      }
    }

    // Check leading unit word
    const normWorking = normalizeArabicLookup(working);
    for (const entry of UNIT_SYNONYMS) {
      const matchedPattern = entry.patterns.find(
        (p) => normWorking === p || normWorking.startsWith(`${p} `),
      );
      if (matchedPattern) {
        const wordCount = matchedPattern.split(/\s+/).length;
        const remainder = working.split(/\s+/).slice(wordCount).join(" ").trim();
        if (remainder) {
          unitLabel = entry.canonical;
          if (entry.dualQty) quantity = entry.dualQty;
          unitExplicit = true;
          working = remainder;
          break;
        }
      }
    }
  }

  const cleanName = working.replace(/^من\s+/, "").trim();
  if (!cleanName) return null;

  if (!unitExplicit && quantity !== "1" && /عيش|رغيف|بيض/.test(cleanName)) {
    unitLabel = "قطعة";
  }

  return {
    name_ar: cleanName,
    quantity,
    unit_label: unitLabel,
    source: "manual",
  };
}

export type ShoppingConversationAction =
  | { kind: "read_list" }
  | { kind: "clear_checked" }
  | { kind: "mark_bought"; targets: string[] }
  | { kind: "remove_items"; targets: string[] }
  | { kind: "add_items"; items: NewShoppingNeedInput[] };

export function parseShoppingConversationTurn(utterance: string): ShoppingConversationAction | null {
  const trimmed = utterance.trim();
  if (!trimmed) return null;
  const norm = normalizeArabicLookup(trimmed);

  // 1. Read / ask what's on the shopping list
  if (
    /^(?:اقرا|اقري|قول|قولي|اعرض|وريني|سمعني)\s+(?:قائمه|القائمه|مشترياتي|الطلبات|النواقص)/.test(norm) ||
    /(?:ايه اللي ناقص|ايه الناقص|عندي ايه في المشتريات|مشترياتي فيها ايه|فاضل ايه نشتريه)/.test(norm)
  ) {
    return { kind: "read_list" };
  }

  // 2. Clear all bought items
  if (/^(?:امسح|احذف|نظف)\s+(?:اللي اشتريته|ما تم شراؤه|المشتراه)/.test(norm)) {
    return { kind: "clear_checked" };
  }

  // 3. Mark item(s) as bought
  const boughtMatch = trimmed.match(/^(?:اشتريت|اشترينا|جبت|جبنا|تم شراء|علم على|خلصت شراء)\s+(.+)$/i);
  if (boughtMatch) {
    const targets = splitShoppingSegments(boughtMatch[1]).map((s) => s.trim()).filter(Boolean);
    if (targets.length > 0) return { kind: "mark_bought", targets };
  }

  // 4. Remove item(s)
  const removeMatch = trimmed.match(/^(?:امسح|احذف|شيل|الغي|إلغاء|الغى)\s+(.+)$/i);
  if (removeMatch) {
    const targets = splitShoppingSegments(removeMatch[1]).map((s) => s.trim()).filter(Boolean);
    if (targets.length > 0) return { kind: "remove_items", targets };
  }

  // 5. Add items (strip conversational lead-in verbs if present)
  const body = trimmed
    .replace(
      /^(?:يا مساعد\s+)?(?:ممكن\s+|لو سمحت\s+)?(?:ضفلي|ضيفلي|ضف|ضيف|اضف|أضف|زود|هاتلنا|هاتلي|هات|عاوزين|عايزين|عاوز|عايز|عاوزه|عايزه|محتاجين|محتاجه|محتاج|سجل|اكتب|حط)(?:\s+(?:لي|لنا|عندي))?\s+/i,
      "",
    )
    .replace(/\s+(?:في قائمه المشتريات|في قائمة المشتريات|لقائمه المشتريات|لقائمة المشتريات|في المشتريات|للمشتريات)$/i, "")
    .trim();

  const items = splitShoppingSegments(body)
    .map(parseSingleShoppingSegment)
    .filter((item): item is NewShoppingNeedInput => item !== null);

  return items.length > 0 ? { kind: "add_items", items } : null;
}

export function isExplicitShoppingCommandForCopilot(utterance: string): boolean {
  const norm = normalizeArabicLookup(utterance);
  return (
    /(?:قائمه المشتريات|للمشتريات|في المشتريات)/.test(norm) &&
    /^(?:ضف|ضيف|اضف|زود|حط|سجل|امسح|احذف|شيل|اشتريت|جبت|اقرا)/.test(norm)
  );
}

export function findMatchingShoppingItems(
  items: ShoppingNeedItem[],
  targets: string[],
  onlyUnchecked = false,
): ShoppingNeedItem[] {
  const normTargets = targets.map(normalizeArabicLookup).filter(Boolean);
  return items.filter((item) => {
    if (onlyUnchecked && item.checked) return false;
    const normItem = normalizeArabicLookup(item.name_ar);
    return normTargets.some((t) => normItem.includes(t) || t.includes(normItem));
  });
}
