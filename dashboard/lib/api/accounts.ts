// Typed API functions for account data — always imported from here, never raw fetch.

import type {
  AccountListResponse,
  AccountSummary,
  CommitteeRole,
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
