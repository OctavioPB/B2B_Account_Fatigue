// Sample priority list and test. Fictional, but every line adds up.

import type { ActionTest, NBAActionType, Priority, PriorityItem } from "@/lib/types";

const ahead = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString();

const HOURS: Record<string, number> = { DEAL_REVIEW: 3, EXEC_ESCALATION: 2, PRICING_TRIGGER: 1, ACCELERATE: 1, RE_ENGAGE: 0.5, NURTURE: 0.25 };
const REDUCTION: Record<string, number> = { DEAL_REVIEW: 0.2, EXEC_ESCALATION: 0.15, PRICING_TRIGGER: 0.05, ACCELERATE: 0.05, RE_ENGAGE: 0.08, NURTURE: 0.02 };
const COST = 75;
const HARM = 0.01;

const nothing = { net_value: null, risk_before: null, risk_after: null, is_measured: null, hours: null, gain: null, time_cost: null, fatigue_cost: null };

function line(domain: string, action: NBAActionType, amount: number, risk: number, fatigue: number, status: PriorityItem["status"], reason: PriorityItem["reason"] = null): PriorityItem {
  const gain = Math.round(amount * risk * REDUCTION[action]);
  const time = HOURS[action] * COST;
  const cost = action === "DEAL_REVIEW" ? 0 : Math.round((amount * HARM * fatigue) / 100);
  return {
    account_domain: domain,
    account_name: null,
    action_type: action,
    status,
    reason,
    amount,
    fatigue_score: fatigue,
    evidence: "ok",
    until: ahead(1),
    net_value: gain - time - cost,
    risk_before: risk,
    risk_after: risk * (1 - REDUCTION[action]),
    is_measured: false,
    hours: HOURS[action],
    gain,
    time_cost: time,
    fatigue_cost: cost,
  };
}

const unranked = (domain: string, action: NBAActionType, status: PriorityItem["status"], reason: PriorityItem["reason"], amount: number | null, fatigue: number): PriorityItem => ({
  ...nothing,
  account_domain: domain,
  account_name: null,
  action_type: action,
  status,
  reason,
  amount,
  fatigue_score: fatigue,
  evidence: null,
  until: ahead(6),
});

export const demoPriority = (): Priority => ({
  computed_at: new Date().toISOString(),
  weekly_hours: 6,
  hourly_cost: COST,
  hours_used: 0.5,
  contact_harm: HARM,
  items: [
    line("acme.com", "DEAL_REVIEW", 120_000, 0.81, 72, "THIS_WEEK"),
    line("globex.com", "EXEC_ESCALATION", 90_000, 0.58, 35, "THIS_WEEK"),
    line("umbrella.com", "EXEC_ESCALATION", 60_000, 0.55, 28, "LATER"),
    line("initech.com", "RE_ENGAGE", 48_000, 0.31, 22, "THIS_WEEK"),
    line("hooli.com", "NURTURE", 30_000, 0.12, 48, "LEAVE", "FATIGUE"),
    line("stark.com", "ACCELERATE", 9_000, 0.08, 10, "LEAVE", "COST"),
    unranked("wayne.com", "COOLDOWN", "PAUSED", null, 75_000, 84),
    unranked("wonka.com", "NURTURE", "UNKNOWN", "NO_AMOUNT", null, 12),
  ],
  effects: [
    { action: "RE_ENGAGE", reference: "NURTURE", outcome: "responded", horizon_days: 30, computed_at: ahead(-2), decisions: 412, accounts: 206, estimate: 0.06, low: -0.02, high: 0.14, problem: null },
    { action: "RE_ENGAGE", reference: "NURTURE", outcome: "lost", horizon_days: 90, computed_at: ahead(-2), decisions: 180, accounts: 96, estimate: null, low: null, high: null, problem: "TOO_FEW_ACCOUNTS" },
  ],
  assumptions: Object.keys(HOURS).map((a) => ({ action_type: a as NBAActionType, hours: HOURS[a], risk_reduction: REDUCTION[a] })),
});

export const demoTest = (): ActionTest => ({
  id: "sample",
  name: "Write or wait",
  rule_action: "RE_ENGAGE",
  alternative: "NURTURE",
  measure: "RESPONDED",
  effect: 0.1,
  horizon: 30,
  accounts_needed: 1180,
  created_by: "Sample user",
  started_at: ahead(-40),
  ended_at: null,
  result: {
    status: "RUNNING",
    accounts: 260,
    accounts_with_result: 204,
    outcome: { alternative: 0.17, rules: 0.21, difference: -0.04, low: -0.23, high: 0.15 },
    opted_out: { alternative: 0.01, rules: 0.02, difference: -0.01, low: -0.09, high: 0.07 },
    ended_because: null,
  },
});
