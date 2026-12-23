// Value Ledger.

import type { LedgerRecord, ValueReport } from "@/lib/types";
import { api } from "./index";

export const fetchValue = (month: string, token: string) => api.get<ValueReport>(`/reports/value/${month}`, token);

export const fetchLedgerRecords = (month: string, figure: string, token: string) =>
  api.get<LedgerRecord[]>(`/reports/value/${month}/${figure}`, token);
