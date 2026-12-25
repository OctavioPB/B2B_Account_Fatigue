// What waits for a person: recommendations without an answer, and work that agents prepared.

import type { AccountListItem, ActionResponse, NBAActionType, Proposal } from "@/lib/types";

export interface ActionItem {
  kind: "action";
  key: string;
  account: AccountListItem & { action_type: NBAActionType };
}

export interface ProposalItem {
  kind: "proposal";
  key: string;
  proposal: Proposal;
}

export type InboxItem = ActionItem | ProposalItem;

export interface Answered {
  item: ActionItem;
  response: ActionResponse;
}

const LEAST_URGENT = 7;
/** Prepared work goes after pauses and deal reviews (1 and 2), and before the other recommendations. */
const PROPOSAL_RANK = 2.5;

const rank = (item: InboxItem) => (item.kind === "proposal" ? PROPOSAL_RANK : (item.account.action_priority ?? LEAST_URGENT));
const fatigue = (item: InboxItem) => (item.kind === "proposal" ? 0 : (item.account.fatigue_score ?? 0));

export function toActionItem(account: AccountListItem): ActionItem | null {
  const { action_type } = account;
  return action_type && { kind: "action", key: `${account.domain}:${action_type}`, account: { ...account, action_type } };
}

/**
 * Most urgent first, then most fatigued. What was answered on this visit keeps its place,
 * so the list does not move under the reader.
 */
export function buildInbox(accounts: AccountListItem[], proposals: Proposal[], answered: Record<string, Answered>): InboxItem[] {
  const open = accounts.filter((a) => !a.action_response).map(toActionItem).filter((i) => i !== null && !answered[i.key]);
  const items: InboxItem[] = [
    ...(open as ActionItem[]),
    ...Object.values(answered).map((a) => a.item),
    ...proposals.map((proposal): ProposalItem => ({ kind: "proposal", key: proposal.id, proposal })),
  ];
  return items.sort((a, b) => rank(a) - rank(b) || fatigue(b) - fatigue(a) || a.key.localeCompare(b.key));
}

/** The next open item after this one, or the first open item. */
export function nextOpen(items: InboxItem[], key: string | undefined, answered: Record<string, Answered>): InboxItem | undefined {
  const at = items.findIndex((i) => i.key === key);
  return [...items.slice(at + 1), ...items.slice(0, Math.max(0, at))].find((i) => !answered[i.key]);
}
