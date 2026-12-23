"use client";

// BRAND.md: "Data States and Evidence". Webhook registration and delivery history.

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, Table, errorText, type Tone } from "@/components/ui";
import { createWebhook, deleteWebhook, fetchDeliveries, fetchWebhooks } from "@/lib/api/settings";
import { demoDeliveries, demoWebhooks } from "@/lib/demo/settings";
import { useLive, useSession } from "@/lib/hooks/useLive";

export const EVENT_TYPES = [
  "nba.created",
  "nba.superseded",
  "cooldown.set",
  "cooldown.cleared",
  "fatigue.high",
  "fatigue.critical",
  "churn.high",
  "churn.critical",
];
const DELIVERY_TONE: Record<string, Tone> = { success: "success", pending: "info", retrying: "warning", failed: "error" };

export function WebhookPanel() {
  const { token, isDemo } = useSession();
  const webhooks = useLive(["webhooks"], fetchWebhooks, demoWebhooks);
  const deliveries = useLive(["deliveries"], fetchDeliveries, demoDeliveries, 30_000);
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState<string[]>([]);
  const [secret, setSecret] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
      webhooks.refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  function register(e: React.FormEvent) {
    e.preventDefault();
    void run(async () => {
      const created = await createWebhook({ target_url: url, event_types: events }, token);
      setSecret(created.signing_secret);
      setUrl("");
      setEvents([]);
    });
  }

  return (
    <div style={{ display: "grid", gap: 20 }}>
      {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
      {secret && (
        <Notice tone="warning" title="Copy the signing secret now. It is not shown again">
          <code style={{ display: "block", fontFamily: "Courier New", fontSize: 12, background: "var(--light)", padding: 10, margin: "8px 0", wordBreak: "break-all" }}>{secret}</code>
          <Button variant="secondary" onClick={() => void navigator.clipboard.writeText(secret)}>Copy</Button>{" "}
          <Button variant="secondary" onClick={() => setSecret(null)}>Done</Button>
        </Notice>
      )}
      <Card>
        <form onSubmit={register} style={{ display: "grid", gap: 16 }}>
          <Field label="Target URL" type="url" pattern="https://.*" required placeholder="https://hooks.example.com/harmoni" hint="Must use https" value={url} onChange={(e) => setUrl(e.target.value)} />
          <fieldset style={{ border: "none", padding: 0, margin: 0, display: "flex", gap: 16, flexWrap: "wrap", fontFamily: "var(--fb)", fontSize: 12 }}>
            <legend style={{ fontWeight: 600, marginBottom: 6 }}>Events</legend>
            {EVENT_TYPES.map((type) => (
              <label key={type}>
                <input
                  type="checkbox"
                  checked={events.includes(type)}
                  onChange={() => setEvents((all) => (all.includes(type) ? all.filter((t) => t !== type) : [...all, type]))}
                />{" "}
                {type}
              </label>
            ))}
          </fieldset>
          <div>
            <Button type="submit" disabled={isDemo || !url || events.length === 0}>Register webhook</Button>
          </div>
        </form>
      </Card>
      {webhooks.error ? (
        <LoadError what="Webhooks" error={webhooks.error} onRetry={webhooks.refetch} />
      ) : !webhooks.data ? (
        <SkeletonCard />
      ) : webhooks.data.length === 0 ? (
        <Notice tone="info" title="No webhooks registered" />
      ) : (
        <Table
          label="Webhooks"
          head={["Target", "Events", "State", ""]}
          rows={webhooks.data.map((w) => ({
            key: w.id,
            cells: [
              <span key="u" style={{ wordBreak: "break-all" }}>{w.target_url}</span>,
              w.event_types.join(", "),
              <Badge key="s" tone={w.failure_count ? "warning" : "success"}>{w.failure_count ? `${w.failure_count} failures in a row` : "working"}</Badge>,
              <Button key="d" variant="danger" disabled={isDemo} onClick={() => void run(() => deleteWebhook(w.id, token))}>Remove</Button>,
            ],
          }))}
        />
      )}
      {deliveries.data && deliveries.data.length > 0 && (
        <Table
          label="Recent deliveries"
          head={["Time", "Event", "Result", "Attempts"]}
          rows={deliveries.data.map((d) => ({
            key: d.id,
            cells: [
              new Date(d.created_at).toLocaleString(),
              d.event_type,
              <span key="r">
                <Badge tone={DELIVERY_TONE[d.status]}>{d.status}</Badge> {d.http_status ?? ""}
              </span>,
              d.attempt_count,
            ],
          }))}
        />
      )}
    </div>
  );
}
