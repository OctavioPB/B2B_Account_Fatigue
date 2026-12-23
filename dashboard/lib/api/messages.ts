// Slack, what is sent to other systems, and agents that ask for access.

import type { AgentRequest, MessageChoices, MessageSettings, SlackConnection } from "@/lib/types";
import { api } from "./index";

export const fetchSlack = (token: string) => api.get<SlackConnection>("/connections/slack", token);

export const fetchSlackUrl = (token: string) => api.get<{ authorize_url: string }>("/connections/slack/authorize", token);

export const finishSlack = (body: { code: string; state: string }, token: string) =>
  api.post<void>("/connections/slack", body, token);

export const disconnectSlack = (token: string) => api.delete("/connections/slack", token);

export const fetchMessageSettings = (token: string) => api.get<MessageSettings>("/connections/settings", token);

export const saveMessageSettings = (choices: MessageChoices, token: string) =>
  api.put<void>("/connections/settings", choices, token);

export const fetchAgentRequest = (request: string, token: string) =>
  api.get<AgentRequest>(`/agents/authorization?request=${encodeURIComponent(request)}`, token);

export const answerAgentRequest = (
  body: { request: string; approve: boolean; channels?: string[]; daily_limit?: number | null },
  token: string,
) => api.post<{ redirect_url: string }>("/agents/authorization", body, token);
