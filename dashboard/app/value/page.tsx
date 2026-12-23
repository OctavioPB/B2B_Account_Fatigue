"use client";

// BRAND.md: "Value Ledger".

import Link from "next/link";
import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, LoadError, Notice, Page, Section, StatCard, Table } from "@/components/ui";
import { fetchLedgerRecords, fetchValue } from "@/lib/api/value";
import { demoRecords, demoValue } from "@/lib/demo/value";
import { useLive } from "@/lib/hooks/useLive";
import type { Activity, ValueReport } from "@/lib/types";

const ACTIVITY: Record<Activity, { label: string; note: string }> = {
  contacts: { label: "Contacts", note: "Outbound, from every connected source" },
  recommendations: { label: "Recommendations", note: "New actions chosen by the rules" },
  accepted: { label: "Accepted", note: "Responses by a person, including changed actions" },
  rejected: { label: "Rejected", note: "Responses by a person" },
  pauses: { label: "Pauses", note: "Started because of high fatigue" },
  held_back: { label: "Held back", note: "Requests that had to wait or were denied" },
  over_limit_allowed: { label: "Over a limit, allowed", note: "Not enforced for this account or at this time" },
  overrides: { label: "Overrides", note: "Limits a person decided against, with a reason" },
  opt_outs: { label: "Opt-outs", note: "Unsubscribes and spam reports" },
};
const METRICS = { replied: "Accounts that replied", met: "Accounts with a meeting", opted_out: "Accounts with an opt-out" };

const grid: React.CSSProperties = { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 16, marginBottom: 16 };
const percent = (share: number | null) => (share === null ? "none yet" : `${(share * 100).toFixed(1)}%`);
const points = (share: number) => `${share > 0 ? "+" : share < 0 ? "−" : ""}${Math.abs(share * 100).toFixed(1)}`;
const date = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

const monthOf = (d: Date) => `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
const shift = (month: string, by: number) => {
  const [year, number] = month.split("-").map(Number);
  return monthOf(new Date(Date.UTC(year, number - 1 + by, 1)));
};

function Figure({ value, label, isOpen, onOpen }: { value: number; label: string; isOpen: boolean; onOpen: () => void }) {
  return (
    <button
      type="button"
      aria-expanded={isOpen}
      aria-label={`${value} ${label}: show records`}
      onClick={onOpen}
      style={{ all: "unset", cursor: "pointer", textDecoration: "underline", textDecorationThickness: 1, textUnderlineOffset: 5 }}
    >
      {value.toLocaleString()}
    </button>
  );
}

function Records({ month, figure }: { month: string; figure: string }) {
  const { data, error, refetch } = useLive(["ledger", month, figure], (t) => fetchLedgerRecords(month, figure, t), demoRecords);
  if (error) return <LoadError what="The records" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  if (data.length === 0) return <Notice tone="info" title="There are no records behind this figure" />;
  return (
    <Table
      label="Records"
      head={["Date", "Account", "Detail", "Record"]}
      rows={data.map((r) => ({
        key: r.source + r.id,
        cells: [
          date(r.at),
          <Link key="a" href={`/accounts/${encodeURIComponent(r.account_domain)}`}>{r.account_domain}</Link>,
          r.detail?.replace(/_/g, " ").toLowerCase() ?? "",
          <code key="r" style={{ fontSize: 11, color: "var(--mid)", wordBreak: "break-all" }}>{r.source} {r.id}</code>,
        ],
      }))}
    />
  );
}

type Open = { figure: string | null; toggle: (figure: string) => void; month: string };

function ComparisonResult({ data, open }: { data: ValueReport["comparison"]; open: Open }) {
  if (!data) {
    return (
      <Notice tone="info" title="No comparison was running">
        Without one, this ledger cannot say what harmoni caused. An administrator can start it on the <Link href="/governor">Governor page</Link>, before limits are enforced.
      </Notice>
    );
  }
  if (!data.enforced_at) return <Notice tone="info" title="The groups are ready, and limits are not enforced yet">Counting starts when they are.</Notice>;
  return (
    <>
      <div style={grid}>
        {(["treatment", "control"] as const).map((arm) => (
          <StatCard
            key={arm}
            label={arm === "treatment" ? "Accounts with limits" : "Accounts without limits"}
            value={<Figure value={data[arm]} label={arm} isOpen={open.figure === arm} onOpen={() => open.toggle(arm)} />}
            note={data.contacts_per_week && `${data.contacts_per_week[arm]} contacts per account and week`}
          />
        ))}
      </div>
      {data.metrics.length === 0 ? (
        <Notice tone="info" title="Too few accounts for a result">Each group needs at least {data.min_accounts}.</Notice>
      ) : (
        <Table
          label="Comparison"
          head={["Since " + date(data.enforced_at), "With limits", "Without limits", "Difference in points", ""]}
          rows={data.metrics.map((m) => ({
            key: m.metric,
            cells: [
              <span key="n">{METRICS[m.metric]}{m.is_primary && <><br /><small style={{ color: "var(--mid)" }}>Main result, chosen in advance</small></>}</span>,
              percent(m.treatment),
              percent(m.control),
              `${points(m.difference)} (95% interval: ${points(m.low)} to ${points(m.high)})`,
              <Badge key="c" tone="neutral">{m.is_conclusive ? "clear difference" : "no clear difference"}</Badge>,
            ],
          }))}
        />
      )}
    </>
  );
}

export default function ValuePage() {
  const now = monthOf(new Date());
  const [month, setMonth] = useState(now);
  const [figure, setFigure] = useState<string | null>(null);
  const { data, error, refetch } = useLive(["value", month], (t) => fetchValue(month, t), demoValue);
  const open: Open = { month, figure, toggle: (f) => setFigure(figure === f ? null : f) };
  const records = (figures: string[]) => figure && figures.includes(figure) && <Records month={month} figure={figure} />;
  const move = (by: number) => {
    setFigure(null);
    setMonth(shift(month, by));
  };

  return (
    <Page nav="Value" title="Value" accent="ledger" subtitle={`${new Date(`${month}-01T00:00:00Z`).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" })}. Counts of what was recorded.`}>
      <div className="no-print" style={{ display: "flex", gap: 8, marginBottom: 32 }}>
        <Button variant="secondary" onClick={() => move(-1)}>Month before</Button>
        <Button variant="secondary" disabled={month === now} onClick={() => move(1)}>Month after</Button>
        <Button variant="secondary" onClick={() => window.print()}>Save as PDF</Button>
      </div>
      {error ? (
        <LoadError what="The ledger" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <>
          {!data.is_complete && <div style={{ marginBottom: 32 }}><Notice tone="info" title="This month is not complete" /></div>}
          <Section eyebrow="Activity" title="What" accent="happened" description="Select a number to see its records. These are counts, not effects.">
            <div style={grid}>
              {(Object.keys(ACTIVITY) as Activity[]).map((key) => (
                <StatCard
                  key={key}
                  label={ACTIVITY[key].label}
                  note={ACTIVITY[key].note}
                  value={<Figure value={data.activity[key]} label={ACTIVITY[key].label} isOpen={figure === key} onOpen={() => open.toggle(key)} />}
                />
              ))}
            </div>
            {records(Object.keys(ACTIVITY))}
          </Section>

          <Section
            eyebrow="Association"
            title="Replies after a"
            accent="recommendation"
            description={`Replies in the ${data.association.horizon_days} days after recommendations whose result became final this month.`}
          >
            <div style={grid}>
              {(["followed", "not_followed"] as const).map((group) => (
                <StatCard
                  key={group}
                  label={group === "followed" ? "Accepted" : "Not accepted"}
                  value={percent(data.association[group].share)}
                  note={
                    <>
                      <Figure value={data.association[group].replied} label="replied" isOpen={figure === `${group}_replied`} onOpen={() => open.toggle(`${group}_replied`)} /> of{" "}
                      <Figure value={data.association[group].recommendations} label="recommendations" isOpen={figure === group} onOpen={() => open.toggle(group)} /> recommendations
                    </>
                  }
                />
              ))}
            </div>
            <Notice tone="neutral" title="Association, not proof of cause">People may accept a recommendation because the account already looks promising.</Notice>
            <div style={{ marginTop: 16 }}>{records(["followed", "followed_replied", "not_followed", "not_followed_replied"])}</div>
          </Section>

          <Section eyebrow="Comparison" title="What the limits" accent="changed" description="Accounts divided at random before limits were enforced. Only this section supports a statement about cause.">
            <ComparisonResult data={data.comparison} open={open} />
            <div style={{ marginTop: 16 }}>{records(["treatment", "control"])}</div>
          </Section>
        </>
      )}
    </Page>
  );
}
