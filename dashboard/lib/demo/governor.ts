// Fictional Governor activity for the demo.

import type { GovernorLogEntry, GovernorOverview, Sender } from "@/lib/types";

const hours = (h: number) => new Date(Date.now() + h * 3_600_000).toISOString();

const entry = (id: string, over: Partial<GovernorLogEntry>): GovernorLogEntry => ({
  id,
  created_at: hours(-3),
  sender: "Marketing sequences",
  account_domain: "nexbank.io",
  channel: "EMAIL",
  purpose: "MARKETING",
  rule_id: "account_limit",
  reason: "The account's limit of 10 units in 7 days would be exceeded",
  evaluated: "DELAY",
  decision: "ALLOW",
  retry_at: hours(31),
  override_reason: null,
  ...over,
});

export const demoGovernor = (): GovernorOverview => ({
  mode: "warn",
  since: hours(-168),
  requests: 412,
  within_limits: 341,
  delayed: 62,
  denied: 9,
  overrides: 11,
  essential: 18,
  budgets: [
    { account_domain: "nexbank.io", units_used: 11, units_limit: 10, paused_until: null },
    { account_domain: "medcore.com", units_used: 5, units_limit: 5, paused_until: hours(96) },
    { account_domain: "cloudstack.io", units_used: 8, units_limit: 10, paused_until: null },
    { account_domain: "greenlogix.com", units_used: 2.5, units_limit: 10, paused_until: null },
  ],
  upcoming: [
    { id: "u1", account_domain: "greenlogix.com", channel: "PHONE", purpose: "DEAL", sender: "Ana Torres", created_at: hours(-0.1), expires_at: hours(0.15) },
    { id: "u2", account_domain: "cloudstack.io", channel: "EMAIL", purpose: "MARKETING", sender: "Marketing sequences", created_at: hours(-0.1), expires_at: hours(6) },
  ],
  conflicts: [
    entry("c1", {}),
    entry("c2", {
      created_at: hours(-9),
      sender: "Research agent",
      account_domain: "medcore.com",
      purpose: "PROSPECTING",
      rule_id: "account_paused",
      reason: "Outreach to this account is paused because its fatigue is high",
      retry_at: hours(96),
    }),
    entry("c3", {
      created_at: hours(-20),
      account_domain: "cloudstack.io",
      rule_id: "opted_out",
      reason: "This person asked not to be contacted",
      evaluated: "DENY",
      decision: "DENY",
      retry_at: null,
    }),
  ],
  override_list: [
    entry("o1", { created_at: hours(-26), sender: "Ana Torres", account_domain: "medcore.com", purpose: "DEAL", rule_id: "account_paused", override_reason: "CUSTOMER_ASKED" }),
  ],
  bypasses: {
    total: 37,
    contacts: 389,
    by_sender: [
      { sender_system: "HUBSPOT", sender_type: "HUMAN", contacts: 29, accounts: 12 },
      { sender_system: "HUBSPOT_MARKETING", sender_type: "AUTOMATION", contacts: 8, accounts: 3 },
    ],
    examples: [
      { account_domain: "nexbank.io", channel: "PHONE", sender_system: "HUBSPOT", sender_type: "HUMAN", occurred_at: hours(-5), role: "CFO" },
    ],
  },
});

const sender = (id: string, over: Partial<Sender>): Sender => ({
  id,
  name: "",
  kind: "AUTOMATION",
  channels: ["EMAIL"],
  purposes: ["MARKETING"],
  daily_limit: null,
  rate_limit_rpm: 600,
  is_active: true,
  created_by: "Ana Torres",
  created_at: hours(-900),
  requests_7d: 288,
  within_limits_7d: 231,
  essential_7d: 0,
  last_request_at: hours(-1),
  ...over,
});

export const demoSenders = (): Sender[] => [
  sender("s1", { name: "Marketing sequences" }),
  sender("s2", { name: "Research agent", kind: "AGENT", purposes: ["PROSPECTING"], daily_limit: 40, requests_7d: 96, within_limits_7d: 84, last_request_at: hours(-9) }),
  sender("s3", { name: "Old dialer", kind: "HUMAN_TOOL", channels: ["PHONE"], purposes: ["DEAL"], is_active: false, requests_7d: 0, within_limits_7d: 0, last_request_at: null }),
];
