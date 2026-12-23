// Sample month and message settings for the demo. Fictional.

import type { Comparison, LedgerRecord, MessageSettings, SlackConnection, ValueReport } from "@/lib/types";

const day = 86_400_000;
const ago = (days: number) => new Date(Date.now() - days * day).toISOString();

export const demoValue = (): ValueReport => ({
  period_start: ago(30),
  period_end: ago(0),
  is_complete: false,
  activity: {
    contacts: 1284,
    recommendations: 143,
    accepted: 61,
    rejected: 18,
    pauses: 12,
    held_back: 74,
    over_limit_allowed: 39,
    overrides: 9,
    opt_outs: 4,
  },
  association: {
    horizon_days: 30,
    followed: { recommendations: 48, replied: 19, share: 0.3958 },
    not_followed: { recommendations: 71, replied: 20, share: 0.2817 },
  },
  comparison: {
    name: "Pilot",
    started_at: ago(45),
    enforced_at: ago(42),
    until: ago(0),
    min_accounts: 20,
    treatment: 104,
    control: 105,
    contacts_per_week: { treatment: 1.9, control: 2.7 },
    metrics: [
      { metric: "replied", is_primary: true, treatment: 0.375, control: 0.3429, difference: 0.0321, low: -0.0966, high: 0.1595, is_conclusive: false },
      { metric: "met", is_primary: false, treatment: 0.1827, control: 0.1619, difference: 0.0208, low: -0.0827, high: 0.1238, is_conclusive: false },
      { metric: "opted_out", is_primary: false, treatment: 0.0096, control: 0.0286, difference: -0.019, low: -0.0717, high: 0.0269, is_conclusive: false },
    ],
  },
});

export const demoRecords = (): LedgerRecord[] =>
  ["northwind.example", "contoso.example", "fabrikam.example"].map((account_domain, i) => ({
    source: "sample",
    id: `sample-${i + 1}`,
    account_domain,
    at: ago(i + 1),
    detail: "Sample record",
  }));

export const demoComparison = (): Comparison => ({
  id: "c-1",
  name: "Pilot",
  control_share: 0.5,
  created_by: "Ana Torres",
  started_at: ago(45),
  treatment: 104,
  control: 105,
});

export const demoSlack = (): SlackConnection => ({ status: "ACTIVE", team_name: "Example team" });

export const demoMessages = (): MessageSettings => ({
  slack_channel: "C0123456789",
  slack_alerts: true,
  slack_summary: true,
  summary_user_ids: ["u-1"],
  hubspot_tasks: false,
  hubspot_state: true,
  hubspot_can_write_tasks: true,
  hubspot_can_write_state: true,
  email_configured: true,
  failed_deliveries: 0,
  last_error: null,
});
