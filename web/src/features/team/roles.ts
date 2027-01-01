import type { components } from "@/lib/api/schema";

export type Role = components["schemas"]["Role"];

/** Highest first. Kept in step with ROLE_RANK in the API, which decides. */
const ORDER: Role[] = ["OWNER", "ADMIN", "MANAGER", "AGENT_MANAGER", "ANALYST", "VIEWER"];

export const ROLE_LABEL: Record<Role, string> = {
  OWNER: "Owner",
  ADMIN: "Admin",
  MANAGER: "Manager",
  AGENT_MANAGER: "Front desk",
  ANALYST: "Analyst",
  VIEWER: "Viewer",
};

export const ROLE_ABOUT: Record<Role, string> = {
  OWNER: "Everything, including deleting the business.",
  ADMIN: "Everything except deleting the business and billing.",
  MANAGER: "Agents, phone numbers, integrations, outgoing calls and the team.",
  AGENT_MANAGER: "Messages, bookings, calls, and editing agents. No team or phone settings.",
  ANALYST: "Reads calls, messages and statistics. Changes nothing.",
  VIEWER: "Sees that calls happened, but not what was said.",
};

/** Roles somebody with this role may give to others: their own and lower. */
export const GRANTABLE = Object.fromEntries(ORDER.map((r, i) => [r, ORDER.slice(i)])) as Record<Role, Role[]>;

/** Only members below you can be changed; owners can also change owners. */
export function canManage(actor: Role | null | undefined, target: Role): boolean {
  if (!actor) return false;
  return actor === "OWNER" || ORDER.indexOf(target) > ORDER.indexOf(actor);
}
