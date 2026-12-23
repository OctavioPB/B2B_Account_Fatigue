// Sample webhooks and CRM connection for the demo. Fictional.

import type { CrmConnection, WebhookDelivery, WebhookResponse } from "@/lib/types";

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
