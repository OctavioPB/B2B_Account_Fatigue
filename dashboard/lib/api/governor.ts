import type { Comparison, GovernorMode, GovernorOverview, NewSender, Sender } from "@/lib/types";
import { api } from "./index";

export const fetchGovernor = (token: string) => api.get<GovernorOverview>("/governor/overview", token);

export const setGovernorMode = (mode: GovernorMode, token: string) => api.put<void>("/governor/mode", { mode }, token);

export const fetchSenders = (token: string) => api.get<Sender[]>("/governor/senders", token);

type WithCredential = Sender & { credential: string };

export const createSender = (sender: NewSender, token: string) =>
  api.post<WithCredential>("/governor/senders", sender, token);

export const updateSender = (id: string, isActive: boolean, token: string) =>
  api.patch<Sender>(`/governor/senders/${encodeURIComponent(id)}`, { is_active: isActive }, token);

export const renewCredential = (id: string, token: string) =>
  api.post<WithCredential>(`/governor/senders/${encodeURIComponent(id)}/credential`, {}, token);

export const fetchComparison = (token: string) => api.get<Comparison | null>("/governor/comparison", token);

export const startComparison = (body: { name: string; control_share: number }, token: string) =>
  api.post<void>("/governor/comparison", body, token);

export const endComparison = (token: string) => api.delete("/governor/comparison", token);
