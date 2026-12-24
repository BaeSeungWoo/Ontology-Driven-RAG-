export type PersonaType = "operator" | "maintenance" | "engineer" | "manager";

export const PERSONA_OPTIONS: Array<{ value: PersonaType; label: string }> = [
  { value: "operator", label: "현장 작업자" },
  { value: "maintenance", label: "정비·보전" },
  { value: "engineer", label: "기술 엔지니어" },
  { value: "manager", label: "관리자" },
];

export const PERSONA_VISIBILITY = {
  operator: process.env.NEXT_PUBLIC_SHOW_PERSONA_OPERATOR !== "false",
  maintenance: process.env.NEXT_PUBLIC_SHOW_PERSONA_MAINTENANCE !== "false",
  engineer: process.env.NEXT_PUBLIC_SHOW_PERSONA_ENGINEER !== "false",
  manager: process.env.NEXT_PUBLIC_SHOW_PERSONA_MANAGER !== "false",
};

export const VISIBLE_PERSONA_OPTIONS = PERSONA_OPTIONS.filter(option => PERSONA_VISIBILITY[option.value]);
