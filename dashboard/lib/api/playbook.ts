import type { Playbook, PlaybookPreview, PlaybookSettings, PlaybookVersion } from "@/lib/types";
import { api } from "./index";

export const fetchPlaybook = (token: string) => api.get<Playbook>("/playbook", token);

export const fetchVersions = (token: string) => api.get<PlaybookVersion[]>("/playbook/versions", token);

export const previewPlaybook = (settings: PlaybookSettings, token: string) =>
  api.post<PlaybookPreview>("/playbook/preview", settings, token);

export const savePlaybook = (
  body: { base_version: number; settings: PlaybookSettings; note: string | null },
  token: string,
) => api.put<PlaybookVersion>("/playbook", body, token);
