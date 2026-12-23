// Sample webhooks and CRM connection for the demo. Fictional.

import type { CrmConnection, Playbook, PlaybookSettings, PlaybookVersion, User, WebhookDelivery, WebhookResponse } from "@/lib/types";

const ago = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();

export const demoWebhooks = (): WebhookResponse[] => [
  {
    id: "wh-1",
    tenant_id: "demo",
    target_url: "https://hooks.example.com/harmoni",
    description: null,
    event_types: ["nba.created", "fatigue.critical"],
    is_active: true,
    failure_count: 0,
    last_success_at: ago(1),
    created_at: ago(900),
  },
];

export const demoDeliveries = (): WebhookDelivery[] => [
  {
    id: "d-1",
    webhook_id: "wh-1",
    event_type: "nba.created",
    status: "success",
    http_status: 200,
    attempt_count: 1,
    delivered_at: ago(1),
    error_detail: null,
    created_at: ago(1),
  },
];

export const demoConnection = (): CrmConnection => ({
  provider: "HUBSPOT",
  status: "ACTIVE",
  external_id: "1234567",
  last_synced_at: ago(0.1),
  last_sync_error: null,
  progress: [
    ["deals", 84],
    ["contacts", 312],
    ["emails", 5210],
    ["calls", 640],
    ["meetings", 198],
  ].map(([object_type, records]) => ({
    object_type: String(object_type),
    status: "DONE",
    records: Number(records),
    error: null,
    updated_at: ago(0.1),
  })),
});

export const demoUsers = (): User[] => [
  { id: "u-1", email: "ana@example.com", name: "Ana Torres", role: "admin", is_active: true, has_password: true },
  { id: "u-2", email: "leo@example.com", name: "Leo Martin", role: "revops", is_active: true, has_password: true },
  { id: "u-3", email: "sam@example.com", name: "Sam Okoye", role: "seller", is_active: true, has_password: false },
];

const weights = (frequency: number, negative: number, decay: number) => ({
  outreach_frequency: frequency,
  negative_signal: negative,
  engagement_decay: decay,
  contact_concentration: 0.1,
  recency: 0.05,
});

const DEFAULTS: PlaybookSettings = {
  fatigue_thresholds: { medium: 30, high: 60, critical: 80 },
  fatigue_weights: {
    DEFAULT: weights(0.3, 0.3, 0.25),
    ENTERPRISE: weights(0.2, 0.35, 0.3),
    MID_MARKET: weights(0.3, 0.3, 0.25),
    SMB: weights(0.35, 0.28, 0.22),
  },
  churn_thresholds: { medium: 0.2, high: 0.5, critical: 0.75 },
  pause_days: { high: 7, critical: 30 },
  contact_budget: { account_per_week: 10, person_per_week: 3 },
  high_intent_score: 70,
  team: { weekly_hours: 40, hourly_cost: 75 },
  variation_share: 0,
  role_weights: { C_SUITE: 1, VP: 0.8, DIRECTOR: 0.6, MANAGER: 0.4, IC: 0.2 },
};

const builtIn: PlaybookVersion = { version: 0, settings: DEFAULTS, note: "Built-in default", created_by: null, created_at: null };

export const demoVersions = (): PlaybookVersion[] => [
  { version: 1, settings: { ...DEFAULTS, pause_days: { high: 10, critical: 30 } }, note: "Longer pause for tired accounts", created_by: "Leo Martin", created_at: ago(200) },
  builtIn,
];

export const demoPlaybook = (): Playbook => ({
  ...demoVersions()[0],
  defaults: DEFAULTS,
  limits: {
    "fatigue_thresholds.medium": { min: 10, max: 50 },
    "fatigue_thresholds.high": { min: 30, max: 75 },
    "fatigue_thresholds.critical": { min: 50, max: 90 },
    "churn_thresholds.medium": { min: 0.05, max: 0.5 },
    "churn_thresholds.high": { min: 0.2, max: 0.75 },
    "churn_thresholds.critical": { min: 0.4, max: 0.95 },
    "pause_days.high": { min: 3, max: 30 },
    "pause_days.critical": { min: 14, max: 90 },
    high_intent_score: { min: 50, max: 95 },
    "contact_budget.account_per_week": { min: 2, max: 50 },
    "contact_budget.person_per_week": { min: 1, max: 10 },
    "fatigue_weights.negative_signal": { min: 0.15, max: 1 },
    "team.weekly_hours": { min: 0, max: 10000 },
    "team.hourly_cost": { min: 0, max: 1000 },
    variation_share: { min: 0, max: 0.2 },
    role_weights: { min: 0, max: 1 },
  },
});
