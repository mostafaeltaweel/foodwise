import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  ApiError,
  type AgeGroup,
  type AllergenCode,
  type DietaryConstraint,
  type Household,
  type HouseholdMemberProfile,
  type MemberProfileStatus,
} from "./lib/api";
import { type Lang } from "./lib/i18n";
import {
  CloseIcon,
  EditIcon,
  PlusIcon,
  ShieldCheckIcon,
  TrashIcon,
  UsersIcon,
} from "./components/Icons";

export const AGE_GROUP_LABELS: Record<AgeGroup, string> = {
  infant: "رضيع (أقل من سنتين)",
  child: "طفل (2 – 12)",
  teen: "مراهق (13 – 17)",
  adult: "بالغ (18 – 59)",
  senior: "كبير سن (60+)",
};

const AGE_GROUP_LABELS_EN: Record<AgeGroup, string> = {
  infant: "Infant (under 2)",
  child: "Child (2 – 12)",
  teen: "Teen (13 – 17)",
  adult: "Adult (18 – 59)",
  senior: "Senior (60+)",
};

export const AGE_GROUP_SHORT: Record<AgeGroup, string> = {
  infant: "رضيع",
  child: "طفل",
  teen: "مراهق",
  adult: "بالغ",
  senior: "كبير سن",
};

const AGE_GROUP_SHORT_EN: Record<AgeGroup, string> = {
  infant: "Infant",
  child: "Child",
  teen: "Teen",
  adult: "Adult",
  senior: "Senior",
};

const STATUS_LABELS: Record<Lang, Record<MemberProfileStatus, string>> = {
  ar: {
    active: "نشط",
    away: "غير موجود مؤقتًا",
    moved_out: "انتقل من المنزل",
    passed_away: "رحمه الله (مؤرشف)",
  },
  en: {
    active: "Active",
    away: "Temporarily away",
    moved_out: "Moved out",
    passed_away: "Archived (memorial)",
  },
};

const AVATAR_COLORS = [
  "#f96302",
  "#15803d",
  "#2563eb",
  "#9333ea",
  "#d97706",
  "#db2777",
];

function formatFeedbackError(error: unknown, fallback: string, lang: Lang): string {
  if (error instanceof ApiError) {
    if (error.status === 403) {
      return lang === "ar"
        ? "هذه العملية متاحة لمالك الأسرة فقط."
        : "Only the household owner can perform this action.";
    }
    if (error.status === 409) {
      return lang === "ar" ? "هذا العنصر مسجّل بالفعل." : "This item already exists.";
    }
    if (error.status === 422) {
      return lang === "ar" ? "راجع البيانات المدخلة وحاول مرة أخرى." : "Please check your inputs and try again.";
    }
  }
  return fallback;
}

export function FamilyHubPanel({
  lang = "ar",
  token,
  household,
  memberProfiles,
  constraints,
  allergenLabels,
  allergenCodes,
  onHouseholdUpdated,
  onMembersChanged,
  onConstraintsChanged,
}: {
  lang?: Lang;
  token: string;
  household: Household;
  memberProfiles: HouseholdMemberProfile[];
  constraints: DietaryConstraint[];
  allergenLabels: Record<AllergenCode, string>;
  allergenCodes: AllergenCode[];
  onHouseholdUpdated: (updated: Household) => void;
  onMembersChanged: (allMembers: HouseholdMemberProfile[]) => void;
  onConstraintsChanged: (next: DietaryConstraint[]) => void;
}) {
  const isEn = lang === "en";
  const ageLabels = isEn ? AGE_GROUP_LABELS_EN : AGE_GROUP_LABELS;
  const ageShort = isEn ? AGE_GROUP_SHORT_EN : AGE_GROUP_SHORT;

  const [hhName, setHhName] = useState(household.name);
  const [hhSize, setHhSize] = useState(household.household_size);
  const [hhBudget, setHhBudget] = useState(household.default_budget_egp ?? "");
  const [hhBusy, setHhBusy] = useState(false);

  const [newName, setNewName] = useState("");
  const [newAgeGroup, setNewAgeGroup] = useState<AgeGroup>("adult");
  const [newBirthYear, setNewBirthYear] = useState("");
  const [newColor, setNewColor] = useState(AVATAR_COLORS[0]);
  const [memberBusy, setMemberBusy] = useState(false);

  const [editingMemberId, setEditingMemberId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editAgeGroup, setEditAgeGroup] = useState<AgeGroup>("adult");
  const [editBirthYear, setEditBirthYear] = useState("");

  const [selectedAllergen, setSelectedAllergen] = useState<AllergenCode>("milk");
  const [allergenScope, setAllergenScope] = useState<string>("whole");
  const [constraintBusy, setConstraintBusy] = useState(false);
  const [deletingConstraintId, setDeletingConstraintId] = useState<string | null>(null);

  const [feedback, setFeedback] = useState<{ tone: "ok" | "warn" | "danger"; text: string; celebrate?: boolean } | null>(null);

  useEffect(() => {
    setHhName(household.name);
    setHhSize(household.household_size);
    setHhBudget(household.default_budget_egp ?? "");
  }, [household]);

  const activeMembers = memberProfiles.filter((m) => m.status === "active");
  const archivedMembers = memberProfiles.filter((m) => m.status !== "active");
  const memberById = new Map(memberProfiles.map((m) => [m.id, m]));

  const saveHousehold = async (event: FormEvent) => {
    event.preventDefault();
    if (!hhName.trim()) return;
    setHhBusy(true);
    setFeedback(null);
    try {
      const updated = await api.updateHousehold(
        household.id,
        {
          name: hhName.trim(),
          household_size: Math.max(1, Math.min(50, hhSize)),
          default_budget_egp: hhBudget.trim() ? hhBudget.trim() : null,
        },
        token,
      );
      onHouseholdUpdated(updated);
      setFeedback({
        tone: "ok",
        text: isEn ? "Household details updated." : "تم تحديث بيانات الأسرة بنجاح.",
      });
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not update household right now." : "تعذر تحديث بيانات الأسرة الآن.", lang),
      });
    } finally {
      setHhBusy(false);
    }
  };

  const addMember = async (event: FormEvent) => {
    event.preventDefault();
    if (!newName.trim()) return;
    setMemberBusy(true);
    setFeedback(null);
    try {
      const created = await api.createMemberProfile(
        household.id,
        {
          display_name: newName.trim(),
          age_group: newAgeGroup,
          birth_year: newBirthYear.trim() ? Number(newBirthYear.trim()) : null,
          avatar_color: newColor,
        },
        token,
      );
      const nextMembers = [...memberProfiles, created];
      onMembersChanged(nextMembers);

      const nextActiveCount = nextMembers.filter((m) => m.status === "active").length;
      if (nextActiveCount > household.household_size) {
        const updatedHh = await api
          .updateHousehold(household.id, { household_size: nextActiveCount }, token)
          .catch(() => null);
        if (updatedHh) onHouseholdUpdated(updatedHh);
      }

      if (newAgeGroup === "infant") {
        setFeedback({
          tone: "ok",
          celebrate: true,
          text: isEn
            ? `Congratulations! ${created.display_name} has joined your household.`
            : `ألف مبروك! تمت إضافة ${created.display_name} إلى أسرتكم.`,
        });
      } else {
        setFeedback({
          tone: "ok",
          text: isEn ? `Added ${created.display_name} to your household.` : `تمت إضافة ${created.display_name} إلى أفراد الأسرة.`,
        });
      }
      setNewName("");
      setNewBirthYear("");
      setNewAgeGroup("adult");
      setNewColor(AVATAR_COLORS[nextMembers.length % AVATAR_COLORS.length]);
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not add member right now." : "تعذر إضافة الفرد الآن.", lang),
      });
    } finally {
      setMemberBusy(false);
    }
  };

  const startEditMember = (member: HouseholdMemberProfile) => {
    setEditingMemberId(member.id);
    setEditName(member.display_name);
    setEditAgeGroup(member.age_group);
    setEditBirthYear(member.birth_year ? String(member.birth_year) : "");
  };

  const saveEditMember = async (event: FormEvent, memberId: string) => {
    event.preventDefault();
    if (!editName.trim()) return;
    setMemberBusy(true);
    setFeedback(null);
    try {
      const updated = await api.updateMemberProfile(
        household.id,
        memberId,
        {
          display_name: editName.trim(),
          age_group: editAgeGroup,
          birth_year: editBirthYear.trim() ? Number(editBirthYear.trim()) : null,
        },
        token,
      );
      onMembersChanged(memberProfiles.map((m) => (m.id === updated.id ? updated : m)));
      setEditingMemberId(null);
      setFeedback({
        tone: "ok",
        text: isEn ? `Updated ${updated.display_name}.` : `تم تحديث بيانات ${updated.display_name}.`,
      });
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not update member." : "تعذر تحديث بيانات الفرد.", lang),
      });
    } finally {
      setMemberBusy(false);
    }
  };

  const changeMemberStatus = async (member: HouseholdMemberProfile, status: MemberProfileStatus) => {
    setMemberBusy(true);
    setFeedback(null);
    try {
      const updated = await api.updateMemberProfile(household.id, member.id, { status }, token);
      onMembersChanged(memberProfiles.map((m) => (m.id === updated.id ? updated : m)));

      if (status === "passed_away") {
        setFeedback({
          tone: "warn",
          text: isEn
            ? "Household updated respectfully and record archived."
            : "تم تحديث أفراد الأسرة وحفظ السجل بهدوء. رحم الله فقيدكم.",
        });
      } else if (status === "moved_out") {
        setFeedback({
          tone: "warn",
          text: isEn
            ? `${member.display_name} archived as moved out.`
            : `تمت أرشفة ${member.display_name} ضمن المنتقلين من المنزل.`,
        });
      } else if (status === "away") {
        setFeedback({
          tone: "warn",
          text: isEn
            ? `${member.display_name} marked as temporarily away.`
            : `تم تسجيل ${member.display_name} كغير موجود مؤقتًا.`,
        });
      } else {
        setFeedback({
          tone: "ok",
          text: isEn
            ? `${member.display_name} returned to active members.`
            : `تمت إعادة ${member.display_name} إلى الأسرة النشطة.`,
        });
      }
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not update member status." : "تعذر تحديث حالة الفرد.", lang),
      });
    } finally {
      setMemberBusy(false);
    }
  };

  const removeMemberPermanently = async (member: HouseholdMemberProfile) => {
    setMemberBusy(true);
    setFeedback(null);
    try {
      await api.deleteMemberProfile(household.id, member.id, token);
      onMembersChanged(memberProfiles.filter((m) => m.id !== member.id));
      onConstraintsChanged(constraints.filter((c) => c.member_profile_id !== member.id));
      setFeedback({
        tone: "ok",
        text: isEn ? `Removed ${member.display_name}.` : `تم حذف ${member.display_name} من القائمة.`,
      });
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not remove member." : "تعذر حذف الفرد.", lang),
      });
    } finally {
      setMemberBusy(false);
    }
  };

  const addConstraint = async (event: FormEvent) => {
    event.preventDefault();
    setConstraintBusy(true);
    setFeedback(null);
    try {
      const created = await api.addDietaryConstraint(
        household.id,
        {
          constraint_type: "allergen",
          allergen_code: selectedAllergen,
          member_profile_id: allergenScope === "whole" ? null : allergenScope,
        },
        token,
      );
      onConstraintsChanged([...constraints, created]);
      const allergenName = allergenLabels[selectedAllergen];
      setFeedback({
        tone: "ok",
        text:
          allergenScope === "whole"
            ? isEn
              ? `Added ${allergenName} allergy for the whole household.`
              : `تمت إضافة حساسية ${allergenName} لكامل الأسرة.`
            : isEn
              ? `Added ${allergenName} allergy for ${memberById.get(allergenScope)?.display_name ?? "member"} only.`
              : `تمت إضافة حساسية ${allergenName} لـ ${memberById.get(allergenScope)?.display_name ?? "الفرد"} فقط.`,
      });
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not add allergen rule." : "تعذر إضافة قيد الحساسية.", lang),
      });
    } finally {
      setConstraintBusy(false);
    }
  };

  const deleteConstraint = async (constraint: DietaryConstraint) => {
    setDeletingConstraintId(constraint.id);
    setFeedback(null);
    try {
      await api.deleteDietaryConstraint(household.id, constraint.id, token);
      onConstraintsChanged(constraints.filter((c) => c.id !== constraint.id));
      setFeedback({
        tone: "ok",
        text: isEn ? "Allergen rule removed." : "تم حذف قيد الحساسية.",
      });
    } catch (error) {
      setFeedback({
        tone: "danger",
        text: formatFeedbackError(error, isEn ? "Could not remove allergen rule." : "تعذر حذف قيد الحساسية.", lang),
      });
    } finally {
      setDeletingConstraintId(null);
    }
  };

  const bannerCls =
    feedback?.tone === "danger"
      ? "border-danger/25 bg-danger-soft text-danger"
      : feedback?.tone === "warn"
        ? "border-border-warm bg-surface-subtle text-ink"
        : "border-safe/25 bg-safe-soft text-safe";

  return (
    <div className="mx-auto w-full max-w-2xl space-y-6">
      {feedback && (
        <div
          className={`rounded-2xl border px-4 py-3 text-sm font-semibold ${bannerCls} ${feedback.celebrate ? "fw-celebrate" : ""}`}
        >
          {feedback.text}
        </div>
      )}

      {/* 1. Household Details & Size Stepper */}
      <section className="fw-card space-y-4 p-6 sm:p-7">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-soft text-brand">
            <UsersIcon className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-lg font-extrabold">{isEn ? "Household Details" : "بيانات الأسرة"}</h2>
            <p className="text-xs text-muted">
              {isEn ? "Update household name, size, or monthly budget anytime." : "عدّل الاسم أو عدد الأفراد أو الميزانية في أي وقت."}
            </p>
          </div>
        </div>

        <form onSubmit={saveHousehold} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label htmlFor="hh-edit-name" className="block text-xs font-bold">
                {isEn ? "Household name" : "اسم الأسرة"}
              </label>
              <input
                id="hh-edit-name"
                required
                maxLength={120}
                className="min-h-11 w-full rounded-xl border bg-white px-3.5 text-sm"
                value={hhName}
                onChange={(e) => setHhName(e.target.value)}
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="hh-edit-size" className="block text-xs font-bold">
                {isEn ? "Household size" : "عدد أفراد الأسرة"}
              </label>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  aria-label={isEn ? "Decrease household size" : "تقليل عدد الأفراد"}
                  onClick={() => setHhSize((cur) => Math.max(1, cur - 1))}
                  className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border bg-white text-lg font-bold text-ink hover:border-brand hover:text-brand"
                >
                  −
                </button>
                <input
                  id="hh-edit-size"
                  type="number"
                  min={1}
                  max={50}
                  required
                  className="min-h-11 min-w-0 flex-1 rounded-xl border bg-white px-3 text-center text-sm font-extrabold"
                  value={hhSize}
                  onChange={(e) => setHhSize(Math.max(1, Math.min(50, Number(e.target.value) || 1)))}
                />
                <button
                  type="button"
                  aria-label={isEn ? "Increase household size" : "زيادة عدد الأفراد"}
                  onClick={() => setHhSize((cur) => Math.min(50, cur + 1))}
                  className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border bg-white text-lg font-bold text-ink hover:border-brand hover:text-brand"
                >
                  +
                </button>
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <div className="flex-1 space-y-1.5">
              <label htmlFor="hh-edit-budget" className="block text-xs font-bold">
                {isEn ? "Default budget (EGP — optional)" : "الميزانية الافتراضية (ج.م — اختياري)"}
              </label>
              <input
                id="hh-edit-budget"
                type="number"
                min={0}
                step="10"
                placeholder={isEn ? "e.g. 3500" : "مثال: 3500"}
                className="min-h-11 w-full rounded-xl border bg-white px-3.5 text-sm"
                value={hhBudget}
                onChange={(e) => setHhBudget(e.target.value)}
              />
            </div>
            <button
              type="submit"
              disabled={hhBusy || !hhName.trim()}
              className="min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {hhBusy ? (isEn ? "Saving..." : "جاري الحفظ...") : isEn ? "Save changes" : "حفظ التعديلات"}
            </button>
          </div>
        </form>
      </section>

      {/* 2. Family Members Roster */}
      <section className="fw-card space-y-5 p-6 sm:p-7">
        <div className="space-y-1">
          <h2 className="text-lg font-extrabold">
            {isEn ? `Household Members (${activeMembers.length})` : `أفراد الأسرة (${activeMembers.length})`}
          </h2>
          <p className="text-xs text-muted">
            {isEn
              ? "Add each member with age group to tailor allergies, portions, and infant safety notes."
              : "أضف كل فرد بعمره التقريبي لتخصيص الحساسيات والكميات وتنبيهات الرضّع."}
          </p>
        </div>

        {activeMembers.length > 0 && (
          <div className="space-y-2.5">
            {activeMembers.map((member) => {
              const memberAllergens = constraints.filter((c) => c.member_profile_id === member.id);
              const isEditing = editingMemberId === member.id;
              return (
                <article key={member.id} className="rounded-2xl border bg-canvas/55 p-4">
                  {isEditing ? (
                    <form onSubmit={(e) => void saveEditMember(e, member.id)} className="space-y-3">
                      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                        <input
                          required
                          maxLength={80}
                          className="min-h-10 rounded-xl border bg-white px-3 text-sm"
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                        />
                        <select
                          aria-label={isEn ? "Age group" : "الفئة العمرية"}
                          className="min-h-10 rounded-xl border bg-white px-2.5 text-sm"
                          value={editAgeGroup}
                          onChange={(e) => setEditAgeGroup(e.target.value as AgeGroup)}
                        >
                          {(Object.keys(ageLabels) as AgeGroup[]).map((ag) => (
                            <option key={ag} value={ag}>{ageLabels[ag]}</option>
                          ))}
                        </select>
                        <input
                          type="number"
                          min={1900}
                          max={2026}
                          placeholder={isEn ? "Birth year" : "سنة الميلاد"}
                          className="min-h-10 rounded-xl border bg-white px-3 text-sm"
                          value={editBirthYear}
                          onChange={(e) => setEditBirthYear(e.target.value)}
                        />
                      </div>
                      <div className="flex gap-2">
                        <button type="submit" disabled={memberBusy} className="min-h-9 rounded-xl bg-brand px-4 text-xs font-bold text-white">
                          {isEn ? "Save" : "حفظ"}
                        </button>
                        <button type="button" onClick={() => setEditingMemberId(null)} className="min-h-9 rounded-xl border bg-white px-4 text-xs font-bold text-muted">
                          {isEn ? "Cancel" : "إلغاء"}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-3">
                        <span
                          className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-sm font-extrabold text-white shadow-xs"
                          style={{ backgroundColor: member.avatar_color }}
                        >
                          {member.display_name.slice(0, 1)}
                        </span>
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-bold text-ink">{member.display_name}</span>
                            <span className="rounded-full border bg-white px-2.5 py-0.5 text-[11px] font-semibold text-muted">
                              {ageShort[member.age_group]}
                              {member.derived_age_years !== null
                                ? isEn
                                  ? ` · ${member.derived_age_years}y`
                                  : ` · ${member.derived_age_years} سنة`
                                : ""}
                            </span>
                            {memberAllergens.length > 0 && (
                              <span className="rounded-full bg-safe-soft px-2 py-0.5 text-[11px] font-bold text-safe">
                                {isEn ? `${memberAllergens.length} allergy` : `${memberAllergens.length} حساسية`}
                              </span>
                            )}
                          </div>
                          {member.age_group === "infant" && (
                            <p className="mt-0.5 text-[11px] font-medium text-brand">
                              {isEn ? "Auto-guard: infant feeding safety enabled" : "تنبيه تلقائي: مراعاة سلامة طعام الرضّع"}
                            </p>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        <button
                          type="button"
                          onClick={() => startEditMember(member)}
                          aria-label={isEn ? `Edit ${member.display_name}` : `تعديل ${member.display_name}`}
                          className="flex h-9 w-9 items-center justify-center rounded-xl border bg-white text-muted hover:border-brand hover:text-brand"
                        >
                          <EditIcon className="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          disabled={memberBusy}
                          onClick={() => void changeMemberStatus(member, "away")}
                          className="min-h-9 rounded-xl border bg-white px-3 font-semibold text-muted hover:border-brand hover:text-ink"
                        >
                          {isEn ? "Away today" : "غير موجود اليوم"}
                        </button>
                        <details className="relative">
                          <summary className="flex min-h-9 cursor-pointer list-none items-center rounded-xl border bg-white px-2.5 font-bold text-muted hover:text-ink">
                            {isEn ? "More" : "المزيد"}
                          </summary>
                          <div className={`absolute z-20 mt-1 w-48 space-y-1 rounded-2xl border bg-white p-2 shadow-lg ${isEn ? "right-0" : "left-0"}`}>
                            <button
                              type="button"
                              onClick={() => void changeMemberStatus(member, "moved_out")}
                              className="block w-full rounded-xl px-3 py-2 text-start text-xs font-semibold text-ink hover:bg-surface-subtle"
                            >
                              {isEn ? "Moved out" : "انتقل من المنزل"}
                            </button>
                            <button
                              type="button"
                              onClick={() => void changeMemberStatus(member, "passed_away")}
                              className="block w-full rounded-xl px-3 py-2 text-start text-xs font-semibold text-ink hover:bg-surface-subtle"
                            >
                              {isEn ? "Archive (memorial)" : "أرشفة (وفاة — حفظ السجل)"}
                            </button>
                            <button
                              type="button"
                              onClick={() => void removeMemberPermanently(member)}
                              className="flex w-full items-center gap-1.5 rounded-xl px-3 py-2 text-start text-xs font-semibold text-danger hover:bg-danger-soft"
                            >
                              <TrashIcon className="h-3.5 w-3.5" />
                              <span>{isEn ? "Delete (added by mistake)" : "حذف (أُضيف بالخطأ)"}</span>
                            </button>
                          </div>
                        </details>
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}

        <form onSubmit={addMember} className="space-y-3.5 rounded-2xl border border-dashed border-brand/35 bg-brand-soft/35 p-4">
          <div className="flex items-center gap-1.5 text-xs font-bold text-brand">
            <PlusIcon className="h-4 w-4" />
            <span>{isEn ? "Add member or newborn" : "إضافة فرد أو مولود جديد"}</span>
          </div>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-[minmax(0,1fr)_8rem]">
            <input
              required
              maxLength={80}
              placeholder={isEn ? "Name (e.g. Salma or Youssef)" : "الاسم (مثال: سلمى أو يوسف)"}
              className="min-h-11 rounded-xl border bg-white px-3.5 text-sm"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
            />
            <input
              type="number"
              min={1900}
              max={2026}
              placeholder={isEn ? "Birth year" : "سنة الميلاد"}
              className="min-h-11 rounded-xl border bg-white px-3 text-sm"
              value={newBirthYear}
              onChange={(e) => setNewBirthYear(e.target.value)}
            />
          </div>
          <div className="flex flex-wrap gap-1.5">
            {(Object.keys(ageShort) as AgeGroup[]).map((ag) => (
              <button
                key={ag}
                type="button"
                onClick={() => setNewAgeGroup(ag)}
                className={`rounded-full border px-3 py-1.5 text-xs font-bold ${
                  newAgeGroup === ag ? "border-brand bg-brand text-white" : "bg-white text-ink hover:border-brand"
                }`}
              >
                {ageShort[ag]}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-muted">{isEn ? "Color:" : "اللون:"}</span>
              {AVATAR_COLORS.map((hex) => (
                <button
                  key={hex}
                  type="button"
                  aria-label={`${isEn ? "Color" : "لون"} ${hex}`}
                  onClick={() => setNewColor(hex)}
                  className={`h-6 w-6 rounded-full border-2 ${newColor === hex ? "scale-110 border-ink" : "border-white"}`}
                  style={{ backgroundColor: hex }}
                />
              ))}
            </div>
            <button
              type="submit"
              disabled={memberBusy || !newName.trim()}
              className="min-h-10 rounded-xl bg-brand px-5 text-xs font-bold text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {memberBusy ? (isEn ? "Adding..." : "جاري الإضافة...") : isEn ? "Add member" : "إضافة الفرد"}
            </button>
          </div>
        </form>

        {archivedMembers.length > 0 && (
          <details className="rounded-2xl border bg-canvas/60 px-4 py-3">
            <summary className="cursor-pointer text-xs font-bold text-muted">
              {isEn
                ? `Inactive or archived members (${archivedMembers.length})`
                : `أفراد غير نشطين أو مؤرشفين (${archivedMembers.length})`}
            </summary>
            <ul className="mt-3 space-y-2 text-xs">
              {archivedMembers.map((member) => (
                <li key={member.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-white px-3.5 py-2.5">
                  <div>
                    <span className="font-bold text-ink">{member.display_name}</span>
                    <span className="mx-2 text-muted">· {STATUS_LABELS[lang][member.status]}</span>
                  </div>
                  {member.status !== "passed_away" && (
                    <button
                      type="button"
                      disabled={memberBusy}
                      onClick={() => void changeMemberStatus(member, "active")}
                      className="font-bold text-brand hover:underline"
                    >
                      {isEn ? "Restore to active" : "إعادة للأسرة النشطة"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>

      {/* 3. Smart Per-Member & Deletable Allergen Shield */}
      <section className="fw-card space-y-5 p-6 sm:p-7">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-safe-soft text-safe">
            <ShieldCheckIcon className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-lg font-extrabold">
              {isEn ? `Allergen Shield (${household.name})` : `درع الحساسية (${household.name})`}
            </h2>
            <p className="text-xs text-muted">
              {isEn
                ? "Protect the whole household or a single member, and remove any rule anytime."
                : "أضف حساسية لكامل الأسرة أو لفرد واحد فقط، واحذف أي قيد بضغطة."}
            </p>
          </div>
        </div>

        {constraints.length === 0 ? (
          <div className="rounded-2xl border border-brand/25 bg-brand-soft/60 px-4 py-3 text-xs font-semibold text-ink">
            {isEn ? "No allergen rules saved yet." : "لا توجد قيود حساسية مسجلة حاليًا."}
          </div>
        ) : (
          <ul className="flex flex-wrap gap-2.5">
            {constraints.map((constraint) => {
              const label =
                constraint.constraint_type === "allergen" && constraint.allergen_code
                  ? isEn
                    ? `${allergenLabels[constraint.allergen_code]} allergy`
                    : `حساسية ${allergenLabels[constraint.allergen_code]}`
                  : constraint.diet_code ?? (isEn ? "Diet rule" : "قيد غذائي");
              const targetMember = constraint.member_profile_id
                ? memberById.get(constraint.member_profile_id)
                : null;
              const scopeText = targetMember
                ? targetMember.display_name
                : isEn
                  ? "Whole household"
                  : "الأسرة كاملة";
              const deleting = deletingConstraintId === constraint.id;
              return (
                <li
                  key={constraint.id}
                  className={`inline-flex items-center gap-2 rounded-full border border-safe/30 bg-safe-soft py-1.5 text-xs font-bold text-safe ${isEn ? "pl-3.5 pr-1.5" : "pr-3.5 pl-1.5"}`}
                >
                  <ShieldCheckIcon className="h-3.5 w-3.5 shrink-0" />
                  <span>{label}</span>
                  <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-semibold text-ink">
                    {scopeText}
                  </span>
                  <button
                    type="button"
                    disabled={deleting}
                    aria-label={isEn ? `Remove ${label}` : `حذف ${label}`}
                    onClick={() => void deleteConstraint(constraint)}
                    className="flex h-6 w-6 items-center justify-center rounded-full bg-white text-muted hover:bg-danger hover:text-white disabled:opacity-50"
                  >
                    <CloseIcon className="h-3 w-3" />
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        <form onSubmit={addConstraint} className="space-y-3 border-t pt-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label htmlFor="allergen-code" className="block text-xs font-bold">
                {isEn ? "Allergen" : "نوع الحساسية"}
              </label>
              <select
                id="allergen-code"
                className="min-h-11 w-full rounded-xl border bg-white px-3.5 text-sm font-semibold"
                value={selectedAllergen}
                onChange={(e) => setSelectedAllergen(e.target.value as AllergenCode)}
              >
                {allergenCodes.map((code) => (
                  <option key={code} value={code}>{allergenLabels[code]}</option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <label htmlFor="allergen-scope" className="block text-xs font-bold">
                {isEn ? "Applies to" : "تنطبق على"}
              </label>
              <select
                id="allergen-scope"
                className="min-h-11 w-full rounded-xl border bg-white px-3.5 text-sm font-semibold"
                value={allergenScope}
                onChange={(e) => setAllergenScope(e.target.value)}
              >
                <option value="whole">{isEn ? "Whole household" : "الأسرة بالكامل"}</option>
                {activeMembers.map((member) => (
                  <option key={member.id} value={member.id}>
                    {isEn ? `${member.display_name} only` : `${member.display_name} فقط`}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <button
            type="submit"
            disabled={constraintBusy}
            className="min-h-11 w-full rounded-xl border-2 border-brand font-bold text-brand hover:bg-brand hover:text-white disabled:opacity-50"
          >
            {constraintBusy ? (isEn ? "Saving..." : "جاري الحفظ...") : isEn ? "Add allergen rule" : "إضافة قيد الحساسية"}
          </button>
          <p className="text-[11px] text-muted">
            {isEn ? "Only the household owner can add or remove rules." : "تعديل وحذف القيود متاح لمالك الأسرة فقط."}
          </p>
        </form>
      </section>
    </div>
  );
}
