import type { ActionTest, NewActionTest, Priority } from "@/lib/types";
import { api } from "./index";

export const fetchPriority = (token: string) => api.get<Priority>("/priority", token);

export const fetchTest = (token: string) => api.get<ActionTest | null>("/experiments", token);

export const startTest = (test: NewActionTest, token: string) => api.post<void>("/experiments", test, token);

export const endTest = (token: string) => api.delete("/experiments", token);
