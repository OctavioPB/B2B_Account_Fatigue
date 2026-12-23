// Typed API functions for account data — always imported from here, never raw fetch.

import type {
  AccountListResponse,
  AccountSummary,
  ActionEvent,
  Benchmark,
  CommitteeMapData,
  CommitteeRole,
  GapReport,
  PlannedContact,
  Recovery,
  TimelineEvent,
} from "@/lib/types";
import { api } from "./index";

export async function fetchAccounts(
  token: string,
  page = 1,
  pageSize = 50
): Promise<AccountListResponse> {
  return api.get<AccountListResponse>(
    `/accounts?page=${page}&page_size=${pageSize}`,
    token
  );
}

export async function fetchAccountSummary(
  domain: string,
  token: string
): Promise<AccountSummary> {
  return api.get<AccountSummary>(`/accounts/${encodeURIComponent(domain)}`, token);
}

export async function fetchTimeline(domain: string, token: string): Promise<TimelineEvent[]> {
  return api.get<TimelineEvent[]>(`/accounts/${encodeURIComponent(domain)}/timeline?limit=20`, token);
}

export async function fetchCommittee(domain: string, token: string): Promise<CommitteeRole[]> {
  return api.get<CommitteeRole[]>(`/accounts/${encodeURIComponent(domain)}/committee`, token);
}

export const fetchCommitteeMap = (domain: string, token: string) =>
  api.get<CommitteeMapData>(`/accounts/${encodeURIComponent(domain)}/committee-map`, token);

/** Null when there are too few similar accounts. */
export const fetchBenchmark = (domain: string, token: string) =>
  api.get<Benchmark | null>(`/accounts/${encodeURIComponent(domain)}/benchmark`, token);

export const fetchRecovery = (domain: string, token: string) =>
  api.get<Recovery>(`/accounts/${encodeURIComponent(domain)}/recovery`, token);

/** Nothing is stored. */
export const askWhatIf = (domain: string, contacts: PlannedContact[], token: string) =>
  api.post<Recovery>(`/accounts/${encodeURIComponent(domain)}/recovery/what-if`, { contacts }, token);

export const recordActionEvent = (actionId: string, event: ActionEvent, token: string) =>
  api.post<void>(`/actions/${encodeURIComponent(actionId)}/events`, event, token);

export const fetchGapReport = (token: string) => api.get<GapReport>("/reports/coordination-gap", token);

export async function ingestSignal(
  domain: string,
  payload: {
    member_email: string;
    signal_type: string;
    channel: string;
    occurred_at: string;
    metadata?: Record<string, unknown>;
  },
  token: string
): Promise<{ accepted: boolean; signal_id: string; account_domain: string }> {
  return api.post(
    `/accounts/${encodeURIComponent(domain)}/signals`,
    payload,
    token
  );
}
