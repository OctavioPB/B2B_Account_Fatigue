"use client";

// BRAND.md: "Priority and Tests".

import Link from "next/link";
import { ActionTestPanel, percent, points } from "@/components/ActionTestPanel";
import { ACTION_META } from "@/components/NBAActionCard";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, LoadError, Notice, Page, Section, Table } from "@/components/ui";
import { fetchPriority } from "@/lib/api/priority";
import { demoPriority } from "@/lib/demo/priority";
import { useLive } from "@/lib/hooks/useLive";
import type { ActionEffect, Priority, PriorityItem } from "@/lib/types";

const REASONS: Record<string, string> = {
  FATIGUE: "Contact would cost more than it helps",
  COST: "The team's time costs more than the expected gain",
  NO_EFFECT: "The action is not expected to lower the risk",
  NO_AMOUNT: "The open deal has no amount",
  NO_RISK: "The churn risk is not computed yet",
};
const STATUS = {
  THIS_WEEK: { tone: "success", label: "this week" },
  LATER: { tone: "neutral", label: "no hours left" },
  ACCEPTED: { tone: "info", label: "accepted" },
} as const;
const OUTCOMES: Record<ActionEffect["outcome"], string> = {
  responded: "Accounts that replied or met",
  opted_out: "Accounts with an opt-out",
  lost: "Accounts with a lost deal",
};
const PROBLEMS: Record<string, string> = {
  TOO_FEW_ACCOUNTS: "No estimate: too few accounts",
  TOO_FEW_EVENTS: "No estimate: it happened too rarely",
  GROUPS_NOT_COMPARABLE: "No estimate: the groups are not alike",
};

const small: React.CSSProperties = { fontSize: 11, color: "var(--mid)" };
const usd = (value: number | null) => (value === null ? "—" : `${value < 0 ? "−" : ""}$${Math.abs(Math.round(value)).toLocaleString("en-US")}`);
const account = (item: PriorityItem) => <Link key="a" href={`/accounts/${encodeURIComponent(item.account_domain)}`}>{item.account_domain}</Link>;
const action = (item: PriorityItem) => ACTION_META[item.action_type].label;

/** One line per account. gain − time − fatigue = net value. */
function Plan({ items }: { items: PriorityItem[] }) {
  if (items.length === 0) return <Notice tone="info" title="No account needs the team's time now">Accounts appear here when they have an open deal, a churn risk and a recommendation.</Notice>;
  return (
    <Table
      label="Accounts by expected value"
      head={["Account", "Recommendation", "Open deals", "Risk of loss", "Expected gain", "Time", "Fatigue", "Net value", ""]}
      rows={items.map((item) => {
        const status = STATUS[item.status as keyof typeof STATUS];
        return {
          key: item.account_domain,
          cells: [
            account(item),
            action(item),
            usd(item.amount),
            <span key="r">
              {percent(item.risk_before)} → {percent(item.risk_after)}
              <br />
              <span style={small}>{item.is_measured ? "measured" : "assumed"}{item.evidence === "insufficient" && ", little data"}</span>
            </span>,
            usd(item.gain),
            <span key="t">{usd(-(item.time_cost ?? 0))}<br /><span style={small}>{item.hours} h</span></span>,
            usd(-(item.fatigue_cost ?? 0)),
            <strong key="n" style={{ fontWeight: 600 }}>{usd(item.net_value)}</strong>,
            <Badge key="s" tone={status.tone}>{status.label}</Badge>,
          ],
        };
      })}
    />
  );
}

function LeaveAlone({ items }: { items: PriorityItem[] }) {
  if (items.length === 0) return <Notice tone="info" title="Every ranked account is worth the time" />;
  return (
    <Table
      label="Accounts to leave alone"
      head={["Account", "Why", "Instead of", "Not acting is better by"]}
      rows={items.map((item) => ({
        key: item.account_domain,
        cells: [
          account(item),
          item.status === "PAUSED" ? `Paused, because contact was too frequent. Until ${new Date(item.until).toLocaleDateString()}` : REASONS[item.reason ?? ""],
          item.status === "PAUSED" ? "—" : action(item),
          item.net_value === null ? "—" : usd(-item.net_value),
        ],
      }))}
    />
  );
}

function Calculation({ data }: { data: Priority }) {
  return (
    <div style={{ display: "grid", gap: 20 }}>
      <Table
        label="Assumptions"
        head={["Recommendation", "Hours", "Risk that it removes"]}
        rows={data.assumptions.map((a) => ({ key: a.action_type, cells: [ACTION_META[a.action_type].label, a.hours, `${percent(a.risk_reduction)} of the risk, assumed`] }))}
      />
      {data.effects.length > 0 && (
        <Table
          label="Measured effects"
          head={["Recommendation", "Compared with", "Within", "Difference in points"]}
          rows={data.effects.map((e) => ({
            key: e.action + e.outcome,
            cells: [
              <span key="a">{ACTION_META[e.action].label}<br /><span style={small}>{OUTCOMES[e.outcome]}</span></span>,
              ACTION_META[e.reference].label,
              `${e.horizon_days} days`,
              e.estimate === null || e.low === null || e.high === null
                ? PROBLEMS[e.problem ?? ""]
                : `${points(e.estimate)} (95% interval: ${points(e.low)} to ${points(e.high)}), ${e.accounts} accounts`,
            ],
          }))}
        />
      )}
    </div>
  );
}

export default function PriorityPage() {
  const { data, error, refetch } = useLive(["priority"], fetchPriority, demoPriority);
  const of = (...statuses: PriorityItem["status"][]) => data?.items.filter((i) => statuses.includes(i.status)) ?? [];
  const unknown = of("UNKNOWN");
  return (
    <Page
      nav="Priority"
      title="Where time"
      accent="changes the most"
      subtitle={data && `${data.weekly_hours} hours a week at ${usd(data.hourly_cost)} an hour. ${data.hours_used} used by accepted recommendations in the last 7 days.`}
    >
      {error ? (
        <LoadError what="The priority list" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <>
          <Section eyebrow="Plan" title="This" accent="week" description="Expected gain minus the cost of the time and of more contact. These are estimates to compare accounts, not a forecast.">
            <Plan items={of("THIS_WEEK", "LATER", "ACCEPTED")} />
          </Section>
          <Section eyebrow="No contact" title="Leave" accent="alone" description="Here, doing nothing is the recommendation.">
            <LeaveAlone items={of("LEAVE", "PAUSED")} />
          </Section>
          {unknown.length > 0 && (
            <Section eyebrow="Missing data" title="Not" accent="ranked" description="These accounts are not worth less. Something is missing to compare them.">
              <Table label="Accounts without a rank" head={["Account", "Recommendation", "What is missing"]} rows={unknown.map((i) => ({ key: i.account_domain, cells: [account(i), action(i), REASONS[i.reason ?? ""]] }))} />
            </Section>
          )}
          <Section
            eyebrow="Method"
            title="How it is"
            accent="calculated"
            description={`Open deals × risk that the action removes − hours × ${usd(data.hourly_cost)} − open deals × ${data.contact_harm * 100}% × fatigue score / 100. The weekly hours and the cost of an hour are in the playbook. An assumed effect is replaced when a measured one is available.`}
          >
            <Calculation data={data} />
          </Section>
        </>
      )}
      <Section eyebrow="Evidence" title="Test one" accent="action" description="Only a comparison at random shows whether an action causes a result.">
        <ActionTestPanel />
      </Section>
    </Page>
  );
}
