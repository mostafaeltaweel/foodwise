import { api, type NotificationEntry } from "../lib/api";
import type { Lang } from "../lib/i18n";
import { CloseIcon } from "./Icons";

interface Props {
  open: boolean;
  onClose: () => void;
  lang: Lang;
  token: string | null;
  notifications: NotificationEntry[];
  onChanged: () => Promise<void>;
}

const TYPE_BADGE: Record<string, { ar: string; en: string; cls: string }> = {
  feedback_reply: { ar: "رد الإدارة", en: "Admin Reply", cls: "bg-brand-soft text-brand" },
  promo_offer: { ar: "عرض خاص", en: "Promo", cls: "bg-safe-soft text-safe" },
  auto_offer: { ar: "مكافأة تلقائية", en: "Reward", cls: "bg-safe-soft text-safe" },
  order_status: { ar: "حالة الطلب", en: "Order", cls: "bg-canvas text-ink" },
  admin_message: { ar: "رسالة", en: "Message", cls: "bg-brand-soft text-brand" },
};

export function NotificationsDrawer({
  open,
  onClose,
  lang,
  token,
  notifications,
  onChanged,
}: Props) {
  const isEn = lang === "en";
  if (!open) return null;

  const handleMarkAll = async () => {
    if (!token) return;
    await api.markAllNotificationsRead(token).catch(() => undefined);
    await onChanged();
  };

  const handleMarkOne = async (id: string) => {
    if (!token) return;
    await api.markNotificationRead(id, token).catch(() => undefined);
    await onChanged();
  };

  const unread = notifications.filter((n) => !n.read_at).length;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-xs"
      onClick={onClose}
    >
      <aside
        className="flex h-full w-full max-w-md flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b px-5 py-4">
          <div>
            <h2 className="text-base font-extrabold text-ink">
              {isEn ? `Notifications (${unread})` : `الإشعارات (${unread} جديد)`}
            </h2>
            <p className="text-[11px] text-muted">
              {isEn
                ? "Order updates, admin replies & personal offers"
                : "تحديثات طلباتك، ردود الإدارة وعروضك الخاصة"}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {unread > 0 && (
              <button
                type="button"
                onClick={() => void handleMarkAll()}
                className="rounded-lg bg-brand-soft px-2.5 py-1.5 text-[11px] font-bold text-brand"
              >
                {isEn ? "Mark all read" : "قراءة الكل"}
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="flex h-9 w-9 items-center justify-center rounded-xl border text-muted hover:bg-canvas"
            >
              <CloseIcon className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
          {!token ? (
            <p className="py-10 text-center text-sm text-muted">
              {isEn ? "Sign in to view your notifications." : "سجّل الدخول لعرض إشعاراتك."}
            </p>
          ) : notifications.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted">
              {isEn ? "No notifications yet." : "لا توجد إشعارات حتى الآن."}
            </p>
          ) : (
            notifications.map((n) => {
              const meta = TYPE_BADGE[n.notification_type] ?? {
                ar: "تنبيه",
                en: "Notice",
                cls: "bg-canvas text-muted",
              };
              const isUnread = !n.read_at;
              return (
                <button
                  key={n.id}
                  type="button"
                  onClick={() => {
                    if (isUnread) void handleMarkOne(n.id);
                  }}
                  className={`block w-full rounded-2xl border p-3.5 text-start transition ${
                    isUnread ? "border-brand/35 bg-brand-soft/35" : "bg-canvas/40 opacity-85"
                  }`}
                >
                  <div className="mb-1 flex items-center justify-between gap-2">
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${meta.cls}`}>
                      {isEn ? meta.en : meta.ar}
                    </span>
                    <span className="text-[10px] text-muted">
                      {new Date(n.created_at).toLocaleString()}
                    </span>
                  </div>
                  <h4 className="text-sm font-extrabold text-ink">{n.title}</h4>
                  <p className="mt-0.5 text-xs leading-relaxed text-muted">{n.body}</p>
                </button>
              );
            })
          )}
        </div>
      </aside>
    </div>
  );
}
