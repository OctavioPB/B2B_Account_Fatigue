// Webhooks and the CRM connection.

import type { CrmConnection, Setup, WebhookCreated, WebhookDelivery, WebhookResponse } from "@/lib/types";
import { api } from "./index";

export const fetchWebhooks = (token: string) => api.get<WebhookResponse[]>("/webhooks", token);

export const fetchDeliveries = (token: string) =>
  api.get<WebhookDelivery[]>("/webhooks/deliveries?limit=20", token);

export const createWebhook = (body: { target_url: string; event_types: string[] }, token: string) =>
  api.post<WebhookCreated>("/webhooks", body, token);

export const deleteWebhook = (id: string, token: string) =>
  api.delete(`/webhooks/${encodeURIComponent(id)}`, token);

export const fetchConnection = (token: string) =>
  api.get<CrmConnection>("/connections/hubspot", token);

export const fetchAuthorizeUrl = (token: string) =>
  api.get<{ authorize_url: string }>("/connections/hubspot/authorize", token);

export const finishConnection = (body: { code: string; state: string }, token: string) =>
  api.post<void>("/connections/hubspot", body, token);

export const disconnect = (token: string) => api.delete("/connections/hubspot", token);

export const fetchSetup = (token: string) => api.get<Setup>("/setup", token);
