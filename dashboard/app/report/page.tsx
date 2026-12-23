"use client";

// BRAND.md: "Coordination Gap Report".

import Link from "next/link";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, LoadError, Notice, Page, Section, StatCard, Table } from "@/components/ui";
import { useGapReport } from "@/lib/hooks/useAccounts";
import type { DealVolume } from "@/lib/types";

const LOW_COVERAGE = 0.8;
const SHOWN = 10;

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const percent = (share: number | null) => (share === null ? "unknown" : `${Math.round(share * 100)}%`);
const names = (values: string[]) => values.map((v) => v.replace(/_/g, " ").toLowerCase()).join(", ");
const row: React.CSSProperties = { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 16, marginBottom: 16 };

const account = (domain: string) => <Link href={`/accounts/${encodeURIComponent(domain)}`}>{domain}</Link>;

function Volume({ label, group }: { label: string; group: DealVolume }) {
  return (
    <StatCard
      label={label}
      value={group.median_contacts_per_week ?? <span style={{ fontSize: 16 }}>Too few deals</span>}
      note={`Median contacts per week, ${group.deals} deals`}
    />
  );
}

export default function ReportPage() {
  const { data, error, refetch } = useGapReport();
  if (!data) {
    return (
      <Page nav="Report" title="Coordination" accent="gap report">
        {error ? <LoadError what="The report" error={error} onRetry={refetch} /> : <SkeletonCard />}
      </Page>
    );
  }

  const { coverage, overlaps, single_contact: single, contact_volume: volume, no_follow_up: waiting } = data;
  if (coverage.contacts === 0) {
    return (
      <Page nav="Report" title="Coordination" accent="gap report">
        <Notice tone="info" title="There is no contact history yet">
          Connect a CRM in Settings. The report covers the last 90 days.
        </Notice>
      </Page>
    );
  }
  return (
    <Page
      nav="Report"
      title="Coordination"
      accent="gap report"
      subtitle={`${day(data.period_start)} to ${day(data.period_end)}. Patterns in your own contact history.`}
    >
      <div className="no-print" style={{ marginBottom: 24 }}>
        <Button onClick={() => window.print()}>Save as PDF</Button>
      </div>

      <Section eyebrow="Coverage" title="What the report" accent="is based on">
        <Notice
          tone={(coverage.sender_known ?? 0) < LOW_COVERAGE ? "warning" : "info"}
          title={`${coverage.contacts} contacts with ${coverage.accounts_contacted} of ${data.accounts} accounts`}
        >
          Sources: {names(coverage.systems)}. Channels: {names(coverage.channels)}. The sender is known for{" "}
          {percent(coverage.sender_known)} of contacts and the recipient for {percent(coverage.person_known)}. Contacts
          made outside these systems are not included. Contacts without a known sender are not counted as overlaps.
        </Notice>
      </Section>

      <Section
        eyebrow="Overlap"
        title="Several senders in"
        accent="one week"
        description="Accounts contacted by two or more people or tools in the same calendar week. Meetings are not counted."
      >
        <div style={row}>
          <StatCard label="Accounts" value={overlaps.accounts} note={`${percent(overlaps.share_of_contacted)} of contacted accounts`} />
          <StatCard label="Weeks with overlap" value={overlaps.weeks} />
        </div>
        {overlaps.examples.length > 0 && (
          <Table
            label="Overlaps"
            head={["Account", "Week of", "Senders", "Of these, people", "Contacts", "Recipients", "Channels"]}
            rows={overlaps.examples.slice(0, SHOWN).map((o) => ({
              key: o.domain + o.week,
              cells: [account(o.domain), day(o.week), o.senders, o.people, o.contacts, o.recipients, names(o.channels)],
            }))}
          />
        )}
      </Section>

      <Section
        eyebrow="Committee"
        title="Only one person"
        accent="contacted"
        description="Accounts with three or more known committee members where every contact went to the same one."
      >
        <div style={row}>
          <StatCard label="Accounts" value={single.accounts} note={`${percent(single.share_of_contacted)} of contacted accounts`} />
        </div>
        {single.examples.length > 0 && (
          <Table
            label="Single-contact committees"
            head={["Account", "Known members", "Contacts", "Person contacted"]}
            rows={single.examples.slice(0, SHOWN).map((s) => ({
              key: s.domain,
              cells: [account(s.domain), s.known, s.contacts, s.contacted_role ?? "Role unknown"],
            }))}
          />
        )}
      </Section>

      <Section
        eyebrow="Volume"
        title="Contact before"
        accent="a result"
        description="Contacts in the four weeks before a deal progressed, was lost, or stopped responding for 30 days."
      >
        <div style={row}>
          <Volume label="Progressed" group={volume.progressed} />
          <Volume label="Lost or quiet" group={volume.lost_or_quiet} />
        </div>
        <Notice tone="neutral" title="Association, not proof of cause">
          Teams may contact an account more often because it is already going quiet.
        </Notice>
      </Section>

      <Section
        eyebrow="Follow-up"
        title="Interest without"
        accent="an answer"
        description="Accounts with a strong interest signal and no outbound contact in the next 7 days."
      >
        <div style={row}>
          <StatCard label="Accounts" value={waiting.accounts} />
        </div>
        {waiting.examples.length > 0 && (
          <Table
            label="Interest without follow-up"
            head={["Account", "Signal on", "Source", "Role"]}
            rows={waiting.examples.slice(0, SHOWN).map((w) => ({
              key: w.domain,
              cells: [account(w.domain), day(w.signal_at), names([w.source]), w.role ?? "Unknown"],
            }))}
          />
        )}
      </Section>
    </Page>
  );
}
