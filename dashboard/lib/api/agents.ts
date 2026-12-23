// Agent workflows, their settings and the approval inbox.

import type {
  AccountBrief,
  AgentSettings,
  AgentSettingsChange,
  ApprovedContent,
  BriefProblem,
  Conclusion,
  DataCheck,
  Proposal,
  RejectionReason,
} from "@/lib/types";
import { api } from "./index";

const path = (domain: string) => `/accounts/${encodeURIComponent(domain)}/brief`;

export const fetchBrief = (domain: string, token: string) => api.get<AccountBrief>(path(domain), token);

export const requestBrief = (domain: string, token: string) => api.post<{ run_id: string }>(path(domain), {}, token);

export const sendBriefFeedback = (runId: string, body: { is_useful: boolean; reason?: BriefProblem }, token: string) =>
  api.post<void>(`/agents/runs/${runId}/feedback`, body, token);

export const fetchAgentSettings = (token: string) => api.get<AgentSettings>("/agents/settings", token);

export const saveAgentSettings = (body: AgentSettingsChange, token: string) =>
  api.put<void>("/agents/settings", body, token);

export type AccountWorkflow = "deal-review" | "committee-coverage" | "re-engagement" | "consensus-kit";

const workflowPath = (domain: string, workflow: AccountWorkflow) => `/accounts/${encodeURIComponent(domain)}/agents/${workflow}`;

export const fetchWorkflow = <T>(domain: string, workflow: AccountWorkflow, token: string) => api.get<T>(workflowPath(domain, workflow), token);

export const requestWorkflow = (domain: string, workflow: AccountWorkflow, token: string) =>
  api.post<{ run_id: string }>(workflowPath(domain, workflow), {}, token);

export const saveConclusion = (runId: string, body: Conclusion, token: string) => api.post<void>(`/agents/runs/${runId}/conclusion`, body, token);

export const fetchDataCheck = (token: string) => api.get<DataCheck>("/agents/data-quality", token);

export const requestDataCheck = (token: string) => api.post<{ run_id: string }>("/agents/data-quality", {}, token);

export const fetchProposals = (history: boolean, token: string) => api.get<Proposal[]>(`/agents/proposals${history ? "?history=true" : ""}`, token);

const proposal = (id: string) => `/agents/proposals/${encodeURIComponent(id)}`;

export const editProposal = (id: string, content_hash: string, changes: Record<string, unknown>, token: string) =>
  api.put<{ content_hash: string }>(proposal(id), { content_hash, changes }, token);

export const approveProposal = (id: string, content_hash: string, token: string) =>
  api.post<{ state: string; warning: string | null }>(`${proposal(id)}/approve`, { content_hash }, token);

export const rejectProposal = (id: string, content_hash: string, reason: RejectionReason, token: string) =>
  api.post<void>(`${proposal(id)}/reject`, { content_hash, reason }, token);

export const closeMessage = (id: string, wasSent: boolean, token: string) =>
  api.post<void>(`${proposal(id)}/${wasSent ? "sent" : "withdraw"}`, {}, token);

export const fetchContent = (token: string) => api.get<ApprovedContent[]>("/agents/content", token);

export const addContent = (body: Pick<ApprovedContent, "title" | "body" | "departments">, token: string) =>
  api.post<{ id: string }>("/agents/content", body, token);

export const removeContent = (id: string, token: string) => api.delete(`/agents/content/${encodeURIComponent(id)}`, token);
