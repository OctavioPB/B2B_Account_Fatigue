// Account Brief and the settings of agent workflows.

import type { AccountBrief, AgentSettings, BriefProblem } from "@/lib/types";
import { api } from "./index";

const path = (domain: string) => `/accounts/${encodeURIComponent(domain)}/brief`;

export const fetchBrief = (domain: string, token: string) => api.get<AccountBrief>(path(domain), token);

export const requestBrief = (domain: string, token: string) => api.post<{ run_id: string }>(path(domain), {}, token);

export const sendBriefFeedback = (runId: string, body: { is_useful: boolean; reason?: BriefProblem }, token: string) =>
  api.post<void>(`/agents/runs/${runId}/feedback`, body, token);

export const fetchAgentSettings = (token: string) => api.get<AgentSettings>("/agents/settings", token);

export const saveAgentSettings = (body: { is_enabled: boolean; monthly_budget_usd: number }, token: string) =>
  api.put<void>("/agents/settings", body, token);
