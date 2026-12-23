import type { Role } from "@/lib/types";

const ORDER: Role[] = ["viewer", "seller", "revops", "admin"];

export const ROLES: { value: Role; label: string }[] = [
  { value: "viewer", label: "Viewer: reads" },
  { value: "seller", label: "Seller: reads and responds to actions" },
  { value: "revops", label: "RevOps: also settings and approvals" },
  { value: "admin", label: "Admin: also people and connections" },
];

/** The API makes the real decision. This only hides controls that would fail. */
export const allows = (role: Role, needed: Role) => ORDER.indexOf(role) >= ORDER.indexOf(needed);
