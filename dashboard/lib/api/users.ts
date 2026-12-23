// Sign-in and people with access.

import type { AccessReview, Role, Session, User } from "@/lib/types";
import { api } from "./index";

export const signIn = (email: string, password: string) =>
  api.post<Session>("/auth/token", { email, password }, "");

export const setPassword = (token: string, password: string) =>
  api.post<void>("/auth/password", { token, password }, "");

export const fetchUsers = (token: string) => api.get<User[]>("/users", token);

export const inviteUser = (body: { email: string; name: string; role: Role }, token: string) =>
  api.post<User & { invite_token: string }>("/users", body, token);

export const updateUser = (id: string, body: { role?: Role; is_active?: boolean }, token: string) =>
  api.patch<User>(`/users/${encodeURIComponent(id)}`, body, token);

export const renewInvite = (id: string, token: string) =>
  api.post<{ invite_token: string }>(`/users/${encodeURIComponent(id)}/invite`, {}, token);

export const fetchAccessReview = (token: string) => api.get<AccessReview>("/users/reviews", token);

/** Sends what was on the screen, so a change in the meantime is refused. */
export const confirmAccess = (people: AccessReview["people"], token: string) =>
  api.post<void>("/users/reviews", { people: people.map(({ id, role }) => ({ id, role })) }, token);
