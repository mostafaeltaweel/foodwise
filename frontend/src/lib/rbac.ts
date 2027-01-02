import type {
  StaffMembership,
  StaffPermissionKey,
  StaffPermissions,
  StaffRoleTemplate,
} from "./api";

export type AllowedPortals = {
  pos: boolean;
  picker: boolean;
  dispatch: boolean;
  driver: boolean;
  admin: boolean;
};

export const ROLE_DEFAULT_PERMS: Record<StaffRoleTemplate, StaffPermissions> = {
  store_admin: {
    can_view_costs: true,
    can_edit_prices: true,
    can_manage_staff: true,
    can_cancel_orders: true,
    can_settle_cash: true,
    can_operate_pos: true,
  },
  catalog_pricing_manager: {
    can_view_costs: true,
    can_edit_prices: true,
    can_manage_staff: false,
    can_cancel_orders: false,
    can_settle_cash: false,
    can_operate_pos: false,
  },
  dispatch_manager: {
    can_view_costs: false,
    can_edit_prices: false,
    can_manage_staff: false,
    can_cancel_orders: true,
    can_settle_cash: true,
    can_operate_pos: true,
  },
  picker_packer: {
    can_view_costs: false,
    can_edit_prices: false,
    can_manage_staff: false,
    can_cancel_orders: false,
    can_settle_cash: false,
    can_operate_pos: false,
  },
  delivery_driver: {
    can_view_costs: false,
    can_edit_prices: false,
    can_manage_staff: false,
    can_cancel_orders: false,
    can_settle_cash: false,
    can_operate_pos: false,
  },
  cashier: {
    can_view_costs: false,
    can_edit_prices: false,
    can_manage_staff: false,
    can_cancel_orders: false,
    can_settle_cash: false,
    can_operate_pos: true,
  },
};

export function computeEffectivePermissions(
  role: StaffRoleTemplate,
  overrides: Partial<Record<StaffPermissionKey, boolean>> | null | undefined,
): StaffPermissions {
  const base = ROLE_DEFAULT_PERMS[role];
  const ov = overrides ?? {};
  return {
    can_view_costs: typeof ov.can_view_costs === "boolean" ? ov.can_view_costs : base.can_view_costs,
    can_edit_prices: typeof ov.can_edit_prices === "boolean" ? ov.can_edit_prices : base.can_edit_prices,
    can_manage_staff: typeof ov.can_manage_staff === "boolean" ? ov.can_manage_staff : base.can_manage_staff,
    can_cancel_orders: typeof ov.can_cancel_orders === "boolean" ? ov.can_cancel_orders : base.can_cancel_orders,
    can_settle_cash: typeof ov.can_settle_cash === "boolean" ? ov.can_settle_cash : base.can_settle_cash,
    can_operate_pos: typeof ov.can_operate_pos === "boolean" ? ov.can_operate_pos : base.can_operate_pos,
  };
}

export function getPortalsForRole(
  role: StaffRoleTemplate,
  overrides?: Partial<Record<StaffPermissionKey, boolean>> | null,
): AllowedPortals {
  const perms = computeEffectivePermissions(role, overrides);
  return {
    pos:
      role === "store_admin" ||
      role === "cashier" ||
      role === "dispatch_manager" ||
      perms.can_operate_pos,
    picker:
      role === "store_admin" ||
      role === "picker_packer" ||
      role === "dispatch_manager",
    dispatch:
      role === "store_admin" ||
      role === "dispatch_manager" ||
      perms.can_settle_cash,
    driver:
      role === "store_admin" ||
      role === "delivery_driver" ||
      role === "dispatch_manager",
    admin:
      role === "store_admin" ||
      role === "catalog_pricing_manager" ||
      perms.can_view_costs ||
      perms.can_edit_prices ||
      perms.can_manage_staff,
  };
}

export function getAllowedPortals(memberships: StaffMembership[]): AllowedPortals {
  const acc: AllowedPortals = {
    pos: false,
    picker: false,
    dispatch: false,
    driver: false,
    admin: false,
  };
  for (const m of memberships) {
    if (!m.is_active) continue;
    const p = getPortalsForRole(m.role_template, m.permissions_override);
    acc.pos = acc.pos || p.pos;
    acc.picker = acc.picker || p.picker;
    acc.dispatch = acc.dispatch || p.dispatch;
    acc.driver = acc.driver || p.driver;
    acc.admin = acc.admin || p.admin;
  }
  return acc;
}
