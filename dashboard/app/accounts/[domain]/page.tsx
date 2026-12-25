"use client";

import { useParams } from "next/navigation";
import { useState } from "react";
import { AccountBrief } from "@/components/AccountBrief";
import { ActionResponsePanel } from "@/components/ActionResponsePanel";
import { AgentWork } from "@/components/AgentWork";
import { bandLabel } from "@/components/AccountTable";
import { CommitteeHeatmap } from "@/components/CommitteeHeatmap";
import { CommitteeMap } from "@/components/CommitteeMap";
import { EvidenceLine } from "@/components/EvidenceLine";
import { FatigueScoreBadge } from "@/components/FatigueScoreBadge";
import { NBAActionCard } from "@/components/NBAActionCard";
import { RecoveryPanel } from "@/components/RecoveryPanel";
import { ScoreNote, ScoreValue } from "@/components/ScoreCertainty";
import { SignalTimeline } from "@/components/SignalTimeline";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Card, LoadError, Notice, Page, Section, StatCard, Tabs, Unknown } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { useAccountSummary, useBenchmark, useCommittee, useTimeline } from "@/lib/hooks/useAccounts";

const grid = (min: number): React.CSSProperties => ({
  display: "grid",
  gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${min}px), 1fr))`,
  gap: 16,
  marginBottom: 20,
});

const points = (value: number) => String(Math.round(value));
const percent = (value: number) => `${Math.round(value * 100)}%`;

const TABS = { overview: "Overview", people: "People", fatigue: "Fatigue", work: "Prepared work" };

export default function AccountDetailPage() {
  const [tab, setTab] = useState<keyof typeof TABS>("overview");
  const params = useParams<{ domain: string }>();
  const domain = decodeURIComponent(params.domain ?? "");
  const summary = useAccountSummary(domain);
  const timeline = useTimeline(domain);
  const committee = useCommittee(domain);
  const benchmark = useBenchmark(domain);
  const { data } = summary;

  if (!data) {
    const isMissing = summary.error instanceof ApiError && summary.error.status === 404;
    return (
      <Page title={domain}>
        {isMissing ? (
          <Notice tone="info" title="This account is not in your workspace">
            It is added when the first event from this company arrives.
          </Notice>
        ) : summary.error ? (
          <LoadError what="The account" error={summary.error} onRetry={summary.refetch} />
        ) : (
          <div style={grid(200)}>{[0, 1, 2].map((i) => <SkeletonCard key={i} />)}</div>
        )}
      </Page>
    );
  }

  const { account, fatigue, intent, churn, current_nba: action } = data;
  return (
    <Page
      title={account.display_name ?? account.domain}
      subtitle={[account.domain, account.industry ?? "—", bandLabel(account.arr_band), `${account.committee_size} known committee members`]
        .filter((part) => part !== "—")
        .join(" · ")}
    >
      <Tabs label="Account" tabs={TABS} value={tab} onChange={setTab}>
        {tab === "overview" && (
          <>
          <div style={grid(200)}>
            <StatCard
              label="Fatigue score"
              value={fatigue ? Math.round(fatigue.score) : <Unknown />}
              note={fatigue && <FatigueScoreBadge score={fatigue.score} severity={fatigue.severity} showScore={false} />}
            />
            <StatCard
              label="Intent score"
              value={intent ? <ScoreValue value={intent.intent_score} evidence={intent.evidence} format={points} /> : <Unknown />}
              note={intent && <ScoreNote score={intent} format={points} />}
            />
            <StatCard
              label="Churn probability"
              tone={churn?.is_high_risk ? "error" : undefined}
              value={churn ? <ScoreValue value={churn.churn_probability} evidence={churn.evidence} format={percent} /> : <Unknown />}
              note={
                churn && (
                  <ScoreNote score={churn} format={percent}>
                    {churn.evidence?.status !== "insufficient" && <div>{`${churn.risk_level.charAt(0)}${churn.risk_level.slice(1).toLowerCase()} risk`}</div>}
                    {churn.time_to_loss && <div>{`Open deal lost within 8 weeks: ${percent(churn.time_to_loss.within_weeks["8"] ?? 0)}`}</div>}
                  </ScoreNote>
                )
              }
            />
          </div>
          <EvidenceLine dataAsOf={data.data_as_of} coverage={data.signal_coverage} />
          <div style={{ ...grid(380), gap: 32 }}>
            <Section title="Next best action">
              {action ? (
                <>
                  <NBAActionCard action={action} />
                  <ActionResponsePanel key={action.id} action={action} onChange={summary.refetch} />
                </>
              ) : (
                <Notice tone="info" title="No active recommendation">Recommendations are computed every hour.</Notice>
              )}
            </Section>
            <Section title="Recent activity">
              {timeline.error ? (
                <LoadError what="The activity" error={timeline.error} onRetry={timeline.refetch} />
              ) : timeline.data ? (
                <SignalTimeline
                  maxItems={8}
                  signals={timeline.data.map((e) => ({
                    id: e.id,
                    signal_type: e.is_probable_machine ? `${e.event_type} (automated)` : e.event_type,
                    channel: e.channel.toLowerCase(),
                    member_name: e.member_title ?? undefined,
                    occurred_at: e.occurred_at,
                  }))}
                />
              ) : (
                <SkeletonCard />
              )}
            </Section>
          </div>
            <AccountBrief domain={domain} />
          </>
        )}
        {tab === "people" && (
          <>
          <CommitteeMap domain={domain} />
          <Section title="Engagement by role" description="Events per person and channel in the last 30 days.">
            {committee.error ? (
              <LoadError what="The committee" error={committee.error} onRetry={committee.refetch} />
            ) : committee.data ? (
              <Card>
                <CommitteeHeatmap
                  data={committee.data.map((m) => ({
                    memberName: m.title ?? "Role unknown",
                    memberTitle: m.seniority.replace(/_/g, " ").toLowerCase(),
                    email: m.email,
                    web: m.web,
                    webinar: m.webinar,
                    crm: m.crm,
                  }))}
                />
              </Card>
            ) : (
              <SkeletonCard />
            )}
          </Section>
          </>
        )}
        {tab === "fatigue" && (
          <>
            <RecoveryPanel domain={domain} />
          {fatigue && fatigue.components.length > 0 && (
            <Section title="What the score is made of">
              <div style={grid(260)}>
                {fatigue.components.map((c) => (
                  <StatCard
                    key={c.name}
                    label={c.name.replace(/_/g, " ")}
                    value={Math.round(c.score)}
                    note={`${Math.round(c.weight * 100)}% of the score`}
                  />
                ))}
              </div>
            </Section>
          )}
          {benchmark.data && (
            <Section
              title="Next to similar accounts"
              description={`Last 30 days, compared with ${benchmark.data.similar_accounts} other contacted accounts of the same size in your workspace.`}
            >
              <div style={grid(260)}>
                <StatCard
                  label="Contacts"
                  value={benchmark.data.contacts_30d}
                  note={`Median of similar accounts: ${benchmark.data.median_contacts_30d}`}
                />
                <StatCard
                  label="People contacted"
                  value={benchmark.data.people_contacted_30d}
                  note={`Median of similar accounts: ${benchmark.data.median_people_contacted_30d}`}
                />
                <StatCard label="More contacts than" value={`${Math.round(benchmark.data.busier_than * 100)}%`} note="of similar accounts" />
              </div>
            </Section>
          )}
          </>
        )}
        {tab === "work" && <AgentWork domain={domain} />}
      </Tabs>
    </Page>
  );
}
