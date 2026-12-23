"use client";

// BRAND.md: "Outreach Governor", "Settings Forms".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, Select, ShownOnce, Table, errorText } from "@/components/ui";
import { createSender, fetchSenders, renewCredential, updateSender } from "@/lib/api/governor";
import { demoSenders } from "@/lib/demo/governor";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { NewSender, SenderKind } from "@/lib/types";

const KINDS: { value: SenderKind; label: string }[] = [
  { value: "AGENT", label: "AI agent" },
  { value: "AUTOMATION", label: "Automation, such as a sequence" },
  { value: "HUMAN_TOOL", label: "Tool used by people" },
];
export const CHANNELS = ["EMAIL", "PHONE", "LINKEDIN", "MEETING", "WEBINAR"];
const PURPOSES = ["PROSPECTING", "MARKETING", "DEAL", "CUSTOMER_SUCCESS", "REPLY", "SUPPORT", "SECURITY", "BILLING", "LEGAL"];
const EMPTY: NewSender = { name: "", kind: "AGENT", channels: ["EMAIL"], purposes: [], daily_limit: 50 };

export const words = (value: string) => value.replace(/_/g, " ").toLowerCase();

export function Choices({ legend, options, chosen, onChange }: { legend: string; options: string[]; chosen: string[]; onChange: (next: string[]) => void }) {
  return (
    <fieldset style={{ border: "none", padding: 0, margin: 0, display: "flex", gap: 14, flexWrap: "wrap", fontFamily: "var(--fb)", fontSize: 12 }}>
      <legend style={{ fontWeight: 600, marginBottom: 6 }}>{legend}</legend>
      {options.map((option) => (
        <label key={option}>
          <input
            type="checkbox"
            checked={chosen.includes(option)}
            onChange={() => onChange(chosen.includes(option) ? chosen.filter((c) => c !== option) : [...chosen, option])}
          />{" "}
          {words(option)}
        </label>
      ))}
    </fieldset>
  );
}

export function SenderPanel() {
  const { token, isDemo, role } = useSession();
  const canEdit = allows(role, "admin");
  const { data, error, refetch } = useLive(["governor", "senders"], fetchSenders, demoSenders);
  const [form, setForm] = useState(EMPTY);
  const [credential, setCredential] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  if (error) return <LoadError what="Senders" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 20 }}>
      {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
      {credential && <ShownOnce title="Copy the credential now. It is not shown again" value={credential} onDone={() => setCredential(null)} />}
      {data.length === 0 ? (
        <Notice tone="info" title="No senders registered">Agents and tools need a credential before they can ask the Governor.</Notice>
      ) : (
        <Table
          label="Senders"
          head={["Sender", "Channels", "Purposes", "Per day", "Last 7 days", "State", ""]}
          rows={data.map((s) => ({
            key: s.id,
            cells: [
              <span key="n">{s.name}<br /><small style={{ color: "var(--mid)" }}>{words(s.kind)}</small></span>,
              s.channels.map(words).join(", "),
              s.purposes.map(words).join(", "),
              s.daily_limit ?? "no limit",
              `${s.within_limits_7d} of ${s.requests_7d} within limits${s.essential_7d ? `, ${s.essential_7d} essential` : ""}`,
              <Badge key="a" tone={s.is_active ? "success" : "error"}>{s.is_active ? "active" : "revoked"}</Badge>,
              canEdit && (
                <span key="b" style={{ display: "flex", gap: 8 }}>
                  {s.is_active && (
                    <Button variant="secondary" disabled={isDemo} onClick={() => void run(async () => setCredential((await renewCredential(s.id, token)).credential))}>
                      New credential
                    </Button>
                  )}
                  <Button variant={s.is_active ? "danger" : "secondary"} disabled={isDemo} onClick={() => void run(async () => void (await updateSender(s.id, !s.is_active, token)))}>
                    {s.is_active ? "Revoke" : "Restore"}
                  </Button>
                </span>
              ),
            ],
          }))}
        />
      )}
      {canEdit && (
        <Card>
          <form
            style={{ display: "grid", gap: 16 }}
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                setCredential((await createSender(form, token)).credential);
                setForm(EMPTY);
              });
            }}
          >
            <div style={{ display: "flex", gap: 16, alignItems: "end", flexWrap: "wrap" }}>
              <Field label="Name" required maxLength={100} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
              <Select label="Kind" options={KINDS} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as SenderKind })} />
              <Field
                label="Contacts per day (optional)"
                type="number"
                min={1}
                value={form.daily_limit ?? ""}
                onChange={(e) => setForm({ ...form, daily_limit: e.target.value ? e.target.valueAsNumber : null })}
              />
            </div>
            <Choices legend="Channels" options={CHANNELS} chosen={form.channels} onChange={(channels) => setForm({ ...form, channels })} />
            <Choices legend="Purposes. Support, security, billing and legal have no limit" options={PURPOSES} chosen={form.purposes} onChange={(purposes) => setForm({ ...form, purposes })} />
            <div>
              <Button type="submit" disabled={isDemo || !form.name || !form.channels.length || !form.purposes.length}>Register sender</Button>
            </div>
          </form>
        </Card>
      )}
    </div>
  );
}
