import type { StaffMembership } from "../lib/api";
import type { Lang } from "../lib/i18n";
import { getAllowedPortals } from "../lib/rbac";

export type PortalPath = "/" | "/picker" | "/dispatch" | "/driver" | "/pos" | "/admin";

interface StaffPortalNavBarProps {
  lang: Lang;
  activePath: PortalPath;
  memberships: StaffMembership[];
  onNavigate: (path: PortalPath) => void;
}

export function StaffPortalNavBar({
  lang,
  activePath,
  memberships,
  onNavigate,
}: StaffPortalNavBarProps) {
  const isEn = lang === "en";
  const activeMemberships = memberships.filter((m) => m.is_active);
  if (activeMemberships.length === 0) return null;

  const portals = getAllowedPortals(activeMemberships);

  const items: Array<{
    path: PortalPath;
    label: string;
    show: boolean;
    idleCls: string;
    activeCls: string;
  }> = [
    {
      path: "/",
      label: isEn ? "Store" : "العميل",
      show: activePath !== "/",
      idleCls: "bg-canvas text-ink hover:bg-ink hover:text-white",
      activeCls: "bg-ink text-white ring-2 ring-ink/20",
    },
    {
      path: "/picker",
      label: "Picker",
      show: portals.picker,
      idleCls: "bg-safe-soft text-safe hover:bg-safe hover:text-white",
      activeCls: "bg-safe text-white ring-2 ring-safe/25",
    },
    {
      path: "/dispatch",
      label: "Dispatch",
      show: portals.dispatch,
      idleCls: "bg-canvas text-ink hover:bg-ink hover:text-white",
      activeCls: "bg-ink text-white ring-2 ring-ink/20",
    },
    {
      path: "/driver",
      label: "Driver & OTP",
      show: portals.driver,
      idleCls: "bg-canvas text-ink hover:bg-ink hover:text-white",
      activeCls: "bg-ink text-white ring-2 ring-ink/20",
    },
    {
      path: "/pos",
      label: "POS",
      show: portals.pos,
      idleCls: "bg-brand-soft text-brand hover:bg-brand hover:text-white",
      activeCls: "bg-brand text-white ring-2 ring-brand/25",
    },
    {
      path: "/admin",
      label: "BI&Admin",
      show: portals.admin,
      idleCls: "bg-brand-soft text-brand hover:bg-brand hover:text-white",
      activeCls: "bg-brand text-white ring-2 ring-brand/25",
    },
  ];

  return (
    <div className="no-print flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-ink/15 bg-white px-4 py-2.5 text-xs shadow-xs">
      <span className="font-bold text-ink">
        {isEn ? "Store Team Portals" : "بوابات فريق المتجر"}
      </span>
      <div className="flex flex-wrap items-center gap-2">
        {items
          .filter((it) => it.show)
          .map((it) => {
            const isActive = activePath === it.path;
            return (
              <button
                key={it.path}
                type="button"
                aria-current={isActive ? "page" : undefined}
                onClick={() => onNavigate(it.path)}
                className={`min-h-8 rounded-lg px-3 font-bold transition ${
                  isActive ? it.activeCls : it.idleCls
                }`}
              >
                {it.label}
              </button>
            );
          })}
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="min-h-8 rounded-lg border border-ink/20 bg-white px-2.5 font-bold text-ink hover:bg-canvas"
          title={isEn ? "Reload App" : "إعادة تشغيل / تحديث التطبيق"}
        >
          {isEn ? "↻ Reload" : "↻ تحديث"}
        </button>
      </div>
    </div>
  );
}
