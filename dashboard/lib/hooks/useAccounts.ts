"use client";

import { fetchAccounts, fetchAccountSummary, fetchCommittee, fetchTimeline } from "@/lib/api/accounts";
import { DEMO_ACCOUNT_LIST, demoCommittee, demoSummary, demoTimeline } from "@/lib/demo/data";
import { useLive } from "./useLive";

export const useAccountList = (page = 1, pageSize = 50) =>
  useLive(["accounts", page, pageSize], (t) => fetchAccounts(t, page, pageSize), () => DEMO_ACCOUNT_LIST);

export const useAccountSummary = (domain: string) =>
  useLive(["account", domain], (t) => fetchAccountSummary(domain, t), () => demoSummary(domain));

export const useTimeline = (domain: string) =>
  useLive(["timeline", domain], (t) => fetchTimeline(domain, t), () => demoTimeline(domain));

export const useCommittee = (domain: string) =>
  useLive(["committee", domain], (t) => fetchCommittee(domain, t), () => demoCommittee(domain));
