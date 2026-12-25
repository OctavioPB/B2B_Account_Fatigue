"use client";

import Link from "next/link";
import { ActionResponsePanel } from "@/components/ActionResponsePanel";
import { EvidenceLine } from "@/components/EvidenceLine";
import { ACTION_META } from "@/components/NBAActionCard";
import { ScoreValue } from "@/components/ScoreCertainty";
import { SignalTimeline } from "@/components/SignalTimeline";
import { SkeletonCard } from "@/components/SkeletonCard";
import { LoadError, Meter, Notice, Unknown } from "@/components/ui";
import { useAccountSummary, useTimeline } from "@/lib/hooks/useAccounts";
import type { ActionItem } from "@/lib/inbox";
import type { AccountSummary, ActionResponse, NBAActionType } from "@/lib/types";

const RECORDED = "Your answer is recorded with the recommendation. harmoni does not contact the account.";
const EFFECT: Partial<Record<NBAActionType, string>> = {
  COOLDOWN: "Outreach is already paused, and it stays paused until the end date. Your answer records if the pause was right.",
};

const points = (value: number) => String(Math.round(value));
const percent = (value: number) => `${Math.round(value * 100)}%`;

function Scores({ fatigue, intent, churn }: Pick<AccountSummary, "fatigue" | "intent" | "churn">) {
  const scores = [
    { label: "Fatigue", color: "var(--fatigue)", share: fatigue?.score, value: fatigue && points(fatigue.score) },
    { label: "Intent", color: "var(--intent)", share: intent?.intent_score, value: intent && <ScoreValue value={intent.intent_score} evidence={intent.evidence} format={points} /> },
    { label: "Churn probability", color: "var(--churn)", share: churn && churn.churn_probability * 100, value: churn && <ScoreValue value={churn.churn_probability} evidence={churn.evidence} format={percent} /> },
  ];
  return (
    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "20px 32px", margin: "26px 0 14px" }}>
      {scores.map(({ label, color, share, value }) => (
        <div key={label}>
          <div className="ui-stat-label">{label}</div>
          <div className="ui-stat-value" style={{ marginBottom: 6 }}>{value ?? <Unknown />}</div>
          {typeof share === "number" && <Meter value={share} color={color} />}
        </div>
      ))}
    </div>
  );
}

/** One recommendation: why, on what evidence, and what an answer does. */
export function ActionDecision({ item, response, onAnswer, titleRef }: {
  item: ActionItem;
  response?: ActionResponse;
  onAnswer: (response: ActionResponse) => void;
  titleRef: React.Ref<HTMLHeadingElement>;
}) {
  const { domain, display_name, action_type } = item.account;
  const summary = useAccountSummary(domain);
  const timeline = useTimeline(domain);
  const { data } = summary;
  const action = data?.current_nba;

  return (
    <>
      <div style={{ color: "var(--mid)" }}>
        {display_name ?? domain} · <Link href={`/accounts/${encodeURIComponent(domain)}`}>Open the account</Link>
      </div>
      <h2 ref={titleRef} tabIndex={-1} className="ui-decision-title">{ACTION_META[action_type].label}</h2>
      {!data ? (
        summary.error ? <LoadError what="The recommendation" error={summary.error} onRetry={summary.refetch} /> : <SkeletonCard lines={4} />
      ) : !action || action.action_type !== action_type ? (
        <Notice tone="info" title="This recommendation ended">A newer one may replace it. Reload the page to see it.</Notice>
      ) : (
        <>
          <p style={{ margin: 0, maxWidth: 680, fontSize: 18 }}>{action.rationale}</p>
          <Scores {...data} />
          <EvidenceLine dataAsOf={data.data_as_of} coverage={data.signal_coverage} />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 300px), 1fr))", gap: "24px 48px", marginBottom: 26 }}>
            <section>
              <h3 className="ui-h3">Latest activity</h3>
              {timeline.error ? (
                <LoadError what="The activity" error={timeline.error} onRetry={timeline.refetch} />
              ) : timeline.data ? (
                <SignalTimeline
                  maxItems={4}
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
            </section>
            <section>
              <h3 className="ui-h3">What your answer does</h3>
              <p style={{ margin: 0 }}>{EFFECT[action_type] ?? RECORDED}</p>
            </section>
          </div>
          <div style={{ borderTop: "1px solid var(--line)", paddingTop: 6 }}>
            <ActionResponsePanel
              key={action.id}
              action={{ ...action, response: action.response ?? response }}
              onChange={(answer) => {
                summary.refetch();
                onAnswer(answer);
              }}
            />
          </div>
        </>
      )}
    </>
  );
}
