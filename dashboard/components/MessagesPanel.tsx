"use client";

// BRAND.md: "Messages, Agents and Comparison".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, errorText } from "@/components/ui";
import { disconnectSlack, fetchMessageSettings, fetchSlack, fetchSlackUrl, saveMessageSettings } from "@/lib/api/messages";
import { fetchUsers } from "@/lib/api/users";
import { demoUsers } from "@/lib/demo/settings";
import { demoMessages, demoSlack } from "@/lib/demo/value";
import { useLive, useSession } from "@/lib/hooks/useLive";
import type { MessageChoices, MessageSettings, SlackConnection } from "@/lib/types";

const text: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 };

function Switch({ label, help, ...props }: React.InputHTMLAttributes<HTMLInputElement> & { label: string; help: string }) {
  return (
    <label style={{ ...text, display: "flex", gap: 10, alignItems: "baseline" }}>
      <input type="checkbox" {...props} />
      <span>
        <strong style={{ fontWeight: 600 }}>{label}</strong>
        <br />
        <span style={{ color: "var(--mid)", fontSize: 12 }}>{help}</span>
      </span>
    </label>
  );
}

function SlackCard({ slack, onChange }: { slack: SlackConnection; onChange: () => void }) {
  const { token, isDemo } = useSession();
  const [problem, setProblem] = useState<string | null>(null);
  const isActive = slack.status === "ACTIVE";

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ ...text, display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap" }}>
      <strong style={{ fontWeight: 600 }}>Slack</strong>
      <Badge tone={isActive ? "success" : slack.status === "NEEDS_RECONNECT" ? "error" : "neutral"}>
        {isActive ? `Connected to ${slack.team_name}` : slack.status === "NEEDS_RECONNECT" ? "Reconnect needed" : "Not connected"}
      </Badge>
      {isActive ? (
        <Button variant="danger" disabled={isDemo} onClick={() => void run(async () => { await disconnectSlack(token); onChange(); })}>
          Disconnect Slack
        </Button>
      ) : (
        <Button disabled={isDemo} onClick={() => void run(async () => window.location.assign((await fetchSlackUrl(token)).authorize_url))}>
          Connect Slack
        </Button>
      )}
      {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
    </div>
  );
}

function Form({ saved, hasSlack, onSaved }: { saved: MessageSettings; hasSlack: boolean; onSaved: () => void }) {
  const { token, isDemo } = useSession();
  const users = useLive(["users"], fetchUsers, demoUsers).data ?? [];
  const [form, setForm] = useState<MessageChoices>({
    slack_channel: saved.slack_channel,
    slack_alerts: saved.slack_alerts,
    slack_summary: saved.slack_summary,
    summary_user_ids: saved.summary_user_ids,
    hubspot_tasks: saved.hubspot_tasks,
    hubspot_state: saved.hubspot_state,
  });
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const change = (part: Partial<MessageChoices>) => {
    setResult(null);
    setForm({ ...form, ...part });
  };
  const canSlack = hasSlack && Boolean(form.slack_channel);
  const reconnect = "Reconnect HubSpot in the section above and allow harmoni to make changes.";

  async function save(e: React.FormEvent) {
    e.preventDefault();
    try {
      await saveMessageSettings(form, token);
      setResult({ ok: true, text: "Saved" });
      onSaved();
    } catch (error) {
      setResult({ ok: false, text: errorText(error) });
    }
  }

  return (
    <form onSubmit={(e) => void save(e)} style={{ display: "grid", gap: 18, marginTop: 20 }}>
      <div style={{ maxWidth: 360 }}>
        <Field
          label="Slack channel ID"
          placeholder="C0123456789"
          disabled={!hasSlack}
          value={form.slack_channel ?? ""}
          onChange={(e) => {
            const channel = e.target.value.trim() || null;
            change({ slack_channel: channel, ...(channel ? {} : { slack_alerts: false, slack_summary: false }) });
          }}
          hint="At the end of the channel's details in Slack. Invite the app to the channel first. It receives a test message."
        />
      </div>
      <Switch
        label="Recommendations in Slack"
        help="Pauses, deal reviews, executive escalations and pricing conversations, with buttons to accept or reject. A person needs a harmoni account with the same email."
        checked={form.slack_alerts}
        disabled={!canSlack}
        onChange={(e) => change({ slack_alerts: e.target.checked })}
      />
      <Switch
        label="Weekly summary in Slack"
        help="Every Monday at 08:00 UTC, about the week before."
        checked={form.slack_summary}
        disabled={!canSlack}
        onChange={(e) => change({ slack_summary: e.target.checked })}
      />
      <Switch
        label="Outreach status in HubSpot"
        help={
          saved.hubspot_can_write_state
            ? "Adds properties to companies, such as “Outreach status: Paused”. Use them in your workflows to stop enrollment."
            : reconnect
        }
        checked={form.hubspot_state}
        disabled={!saved.hubspot_can_write_state && !form.hubspot_state}
        onChange={(e) => change({ hubspot_state: e.target.checked })}
      />
      <Switch
        label="Tasks in HubSpot"
        help={saved.hubspot_can_write_tasks ? "Creates a task for the company’s owner when someone accepts a recommendation." : reconnect}
        checked={form.hubspot_tasks}
        disabled={!saved.hubspot_can_write_tasks && !form.hubspot_tasks}
        onChange={(e) => change({ hubspot_tasks: e.target.checked })}
      />
      <fieldset disabled={!saved.email_configured} style={{ ...text, border: "none", margin: 0, padding: 0 }}>
        <legend style={{ fontWeight: 600 }}>Weekly summary by email</legend>
        {saved.email_configured ? (
          users
            .filter((u) => u.is_active)
            .map((u) => (
              <label key={u.id} style={{ marginRight: 16 }}>
                <input
                  type="checkbox"
                  checked={form.summary_user_ids.includes(u.id)}
                  onChange={(e) =>
                    change({ summary_user_ids: e.target.checked ? [...form.summary_user_ids, u.id] : form.summary_user_ids.filter((i) => i !== u.id) })
                  }
                />{" "}
                {u.name}
              </label>
            ))
        ) : (
          <span style={{ color: "var(--mid)", fontSize: 12 }}>Email is not configured for this installation.</span>
        )}
      </fieldset>
      {result && <Notice tone={result.ok ? "success" : "error"} title={result.ok ? result.text : "The settings were not saved"}>{result.ok ? null : result.text}</Notice>}
      <div>
        <Button type="submit" disabled={isDemo}>Save messages</Button>
      </div>
    </form>
  );
}

export function MessagesPanel() {
  const slack = useLive(["slack"], fetchSlack, demoSlack);
  const settings = useLive(["messages"], fetchMessageSettings, demoMessages);
  const error = slack.error ?? settings.error;
  if (error) return <LoadError what="Messages" error={error} onRetry={() => { slack.refetch(); settings.refetch(); }} />;
  if (!slack.data || !settings.data) return <SkeletonCard />;
  return (
    <Card>
      <SlackCard slack={slack.data} onChange={slack.refetch} />
      {settings.data.failed_deliveries > 0 && (
        <div style={{ marginTop: 16 }}>
          <Notice tone="warning" title={`${settings.data.failed_deliveries} messages were not delivered in the last 7 days`}>{settings.data.last_error}</Notice>
        </div>
      )}
      <Form saved={settings.data} hasSlack={slack.data.status === "ACTIVE"} onSaved={settings.refetch} />
    </Card>
  );
}
