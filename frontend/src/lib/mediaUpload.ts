import { supabase } from "./supabase";

const BUCKET = "product-media";
const MAX_BYTES = 2 * 1024 * 1024;
const ALLOWED_TYPES = new Map<string, string>([
  ["image/jpeg", "jpg"],
  ["image/png", "png"],
  ["image/webp", "webp"],
]);

/**
 * Upload a product or banner image directly to Supabase Storage (`product-media`)
 * under `<storeId>/<timestamp>-<rand>.<ext>` (enforced by RBAC storage policy).
 */
export async function uploadStoreMedia(storeId: string, file: File): Promise<string> {
  if (!supabase) {
    throw new Error("Supabase Storage غير مفعّل في هذه البيئة.");
  }
  const ext = ALLOWED_TYPES.get(file.type);
  if (!ext) {
    throw new Error("صيغة الصورة غير مدعومة. اختر JPG أو PNG أو WebP.");
  }
  if (file.size > MAX_BYTES) {
    throw new Error("حجم الصورة يتجاوز الحد الأقصى (2 ميجابايت).");
  }
  const rand = Math.random().toString(36).slice(2, 10);
  const path = `${storeId}/${Date.now()}-${rand}.${ext}`;
  const { error } = await supabase.storage.from(BUCKET).upload(path, file, {
    contentType: file.type,
    cacheControl: "31536000",
    upsert: false,
  });
  if (error) {
    throw new Error(error.message || "فشل رفع الصورة.");
  }
  const { data } = supabase.storage.from(BUCKET).getPublicUrl(path);
  return data.publicUrl;
}
