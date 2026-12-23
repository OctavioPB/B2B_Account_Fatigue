"use client";

// BRAND.md: "Outreach Governor".

import Link from "next/link";
import { useState } from "react";
import { ComparisonPanel } from "@/components/ComparisonPanel";
import { SenderPanel, words } from "@/components/SenderPanel";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, LoadError, Notice, Page, Section, Select, Table, errorText, type Tone } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchGovernor, setGovernorMode } from "@/lib/api/governor";
import { demoGovernor } from "@/lib/demo/governor";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { GovernorLogEntry, GovernorMode } from "@/lib/types";

const MODES: Record<GovernorMode, string> = {
  observe: "Observe: every request is allowed and recorded",
  warn: "Warn: every request is allowed, and the sender is told about the limit",
  enforce: "Enforce: requests over a limit wait",
};
const REFRESH = 30_000;

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const account = (domain: string) => <Link href={`/accounts/${encodeURIComponent(domain)}`}>{domain}</Link>;

function Budget({ used, limit }: { used: number; limit: number }) {
  const share = used / limit;
  const color = share >= 1 ? "#E03448" : share >= 0.8 ? "#F07020" : "var(--primary)";
  return (
    <div style={{ minWidth: 140 }}>
      {used} of {limit} units
      <div style={{ height: 4, borderRadius: 2, marginTop: 6, backgroundColor: "var(--primary-10)" }}>
        <div style={{ height: 4, borderRadius: 2, width: `${Math.min(100, share * 100)}%`, backgroundColor: color }} />
      </div>
    </div>
  );
}

function Answer({ entry }: { entry: GovernorLogEntry }) {
  const applied = entry.decision === entry.evaluated;
  const tone: Tone = entry.evaluated === "DENY" ? "error" : "warning";
  const label = entry.evaluated === "DENY" ? (applied ? "denied" : "would be denied") : applied ? "waits" : "would wait";
  return <Badge tone={tone}>{label}</Badge>;
}

function ModeControl({ mode, onChange }: { mode: GovernorMode; onChange: () => void }) {
  const { token, isDemo } = useSession();
  const [next, setNext] = useState(mode);
  const [problem, setProblem] = useState<string | null>(null);

  async function save() {
    setProblem(null);
    try {
      await setGovernorMode(next, token);
      onChange();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 12, marginBottom: 40 }}>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        <Select
          label="Mode"
          value={next}
          onChange={(e) => setNext(e.target.value as GovernorMode)}
          options={Object.entries(MODES).map(([value, label]) => ({ value, label }))}
        />
        <Button disabled={isDemo || next === mode} onClick={() => void save()}>Change mode</Button>
      </div>
      {next === "enforce" && mode !== "enforce" && (
        <Notice tone="warning" title="Senders that ask will start to wait">
          Check the conflicts below first. Each one would have stopped a contact.
        </Notice>
      )}
      {problem && <Notice tone="error" title="The mode was not changed">{problem}</Notice>}
    </div>
  );
}

export default function GovernorPage() {
  const { role } = useSession();
  const { data, error, refetch } = useLive(["governor"], fetchGovernor, demoGovernor, REFRESH);

  if (!data) {
    const isOff = error instanceof ApiError && error.status === 503;
    return (
      <Page nav="Governor" title="Outreach" accent="governor">
        {isOff ? (
          <Notice tone="info" title="The Governor is not enabled for this installation">Set FEATURE_GOVERNOR=true to use it.</Notice>
        ) : error ? (
          <LoadError what="The Governor" error={error} onRetry={refetch} />
        ) : (
          <SkeletonCard />
        )}
      </Page>
    );
  }

  const { bypasses } = data;
  return (
    <Page
      nav="Governor"
      title="Outreach"
      accent="governor"
      subtitle={MODES[data.mode]}
      stats={[
        { value: data.requests, label: "Requests in 7 days" },
        { value: data.delayed + data.denied, label: "Over a limit" },
        { value: data.overrides, label: "Overrides by people" },
        { value: bypasses.total, label: "Contacts made without asking" },
      ]}
    >
      {allows(role, "admin") && <ModeControl key={data.mode} mode={data.mode} onChange={refetch} />}

      <Section
        eyebrow="Budgets"
        title="Accounts closest to"
        accent="their limit"
        description="One email to one person is one unit, and a call is two. The limit is for any 7 days, and is halved at medium fatigue."
      >
        {data.budgets.length === 0 ? (
          <Notice tone="info" title="No contacts in the last 7 days" />
        ) : (
          <Table
            label="Budgets"
            head={["Account", "Used", "Outreach"]}
            rows={data.budgets.map((b) => ({
              key: b.account_domain,
              cells: [
                account(b.account_domain),
                <Budget key="b" used={b.units_used} limit={b.units_limit} />,
                b.paused_until ? <Badge key="p" tone="error">paused until {when(b.paused_until)}</Badge> : <Badge key="p" tone="success">open</Badge>,
              ],
            }))}
          />
        )}
      </Section>

      <Section eyebrow="Conflicts" title="Requests over" accent="a limit" description={`${data.essential} essential messages passed without a limit.`}>
        {data.conflicts.length === 0 ? (
          <Notice tone="success" title="No request was over a limit" />
        ) : (
          <Table
            label="Conflicts"
            head={["Time", "Account", "Sender", "Contact", "Answer", "Reason", "Possible from"]}
            rows={data.conflicts.map((c) => ({
              key: c.id,
              cells: [when(c.created_at), account(c.account_domain), c.sender, `${words(c.channel)}, ${words(c.purpose)}`, <Answer key="a" entry={c} />, c.reason, c.retry_at ? when(c.retry_at) : "—"],
            }))}
          />
        )}
      </Section>

      <Section eyebrow="Reserved" title="Upcoming" accent="contacts" description="Approved and not sent yet. A reservation that is not confirmed ends by itself.">
        {data.upcoming.length === 0 ? (
          <Notice tone="info" title="Nothing is reserved" />
        ) : (
          <Table
            label="Upcoming contacts"
            head={["Account", "Sender", "Contact", "Held until"]}
            rows={data.upcoming.map((u) => ({
              key: u.id,
              cells: [account(u.account_domain), u.sender, `${words(u.channel)}, ${words(u.purpose)}`, when(u.expires_at)],
            }))}
          />
        )}
      </Section>

      <Section eyebrow="Overrides" title="Decided by" accent="a person">
        {data.override_list.length === 0 ? (
          <Notice tone="info" title="No overrides in the last 7 days" />
        ) : (
          <Table
            label="Overrides"
            head={["Time", "Person", "Account", "Limit", "Reason given"]}
            rows={data.override_list.map((o) => ({
              key: o.id,
              cells: [when(o.created_at), o.sender, account(o.account_domain), o.reason, words(o.override_reason ?? "")],
            }))}
          />
        )}
      </Section>

      <Section
        eyebrow="Reconciliation"
        title="Contacts made"
        accent="without asking"
        description={`${bypasses.total} of ${bypasses.contacts} contacts in the CRM have no reservation. They still use the account's budget.`}
      >
        {bypasses.by_sender.length > 0 && (
          <div style={{ display: "grid", gap: 16 }}>
            <Table
              label="By source"
              head={["Source", "Sent by", "Contacts", "Accounts"]}
              rows={bypasses.by_sender.map((b) => ({
                key: b.sender_system + b.sender_type,
                cells: [words(b.sender_system), words(b.sender_type), b.contacts, b.accounts],
              }))}
            />
            <Table
              label="Latest contacts without a reservation"
              head={["Time", "Account", "Role", "Channel", "Source"]}
              rows={bypasses.examples.map((b, i) => ({
                key: String(i),
                cells: [when(b.occurred_at), account(b.account_domain), b.role ?? "Unknown", words(b.channel), words(b.sender_system)],
              }))}
            />
          </div>
        )}
      </Section>

      <Section eyebrow="Pilot" title="Controlled" accent="comparison" description="Shows whether limits change results. Part of the accounts, chosen at random, continues without them.">
        <ComparisonPanel mode={data.mode} />
      </Section>

      <Section eyebrow="Access" title="Agents and" accent="tools" description="Only registered senders can ask. Revoking one takes effect on its next request.">
        <SenderPanel />
      </Section>
    </Page>
  );
}
