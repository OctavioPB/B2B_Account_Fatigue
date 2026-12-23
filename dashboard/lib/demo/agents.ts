// A fictional brief for the demo. Written by hand, not by a model.

import type { AccountBrief, AgentSettings } from "@/lib/types";

const ago = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString();
const item = (id: string, text: string, days: number, source: string) => ({ id, text, at: ago(days).slice(0, 10), source, source_ids: [] });

export const demoBrief = (): AccountBrief => ({
  is_enabled: true,
  state: "completed",
  error_code: null,
  run_id: "sample",
  created_at: ago(1),
  cost_usd: null,
  model: "sample text",
  brief: {
    status: "ok",
    changes: [
      { text: "Contacts rose from 9 to 21 in 30 days, while replies and meetings fell from 3 to 0.", evidence: ["E1", "E2", "E3", "E4"] },
      { text: "The finance executive has not replied or met in the last 30 days.", evidence: ["E5"] },
    ],
    importance: [{ text: "The deal is planned to close on 15 January, and the finance executive is silent.", evidence: ["E5", "E6"] }],
    questions: ["Who approves the budget now?", "Is the close date still agreed with the customer?"],
  },
  evidence: [
    item("E1", "Contacts sent in the last 30 days: 21", 1, "fct_outreach_touch"),
    item("E2", "Contacts sent in the 30 days before: 9", 31, "fct_outreach_touch"),
    item("E3", "Replies and meetings in the last 30 days: 0", 1, "fct_outreach_touch"),
    item("E4", "Replies and meetings in the 30 days before: 3", 31, "fct_outreach_touch"),
    item("E5", "Committee, finance executive: 1 known, 0 replied or met in the last 30 days", 1, "committee_members"),
    item("E6", "Deal open, amount 48,000 USD, close date 15 January", 20, "deals"),
  ],
  has_newer_activity: false,
  my_feedback: null,
});

export const demoAgentSettings = (): AgentSettings => ({
  is_enabled: true,
  monthly_budget_usd: 20,
  spent_usd: 0,
  completed: 0,
  average_cost_usd: null,
});
