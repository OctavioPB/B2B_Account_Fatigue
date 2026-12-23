"use client";

// BRAND.md: Page Structure Order, banner stat row, "Data States and Evidence".

import Link from "next/link";
import { AccountTable } from "@/components/AccountTable";
import { ACTION_META } from "@/components/NBAActionCard";
import { SkeletonRow } from "@/components/SkeletonCard";
import { LoadError, Notice, Page, Section, StatCard } from "@/components/ui";
import { fetchSetup } from "@/lib/api/settings";
import { demoSetup } from "@/lib/demo/settings";
import { useAccountList } from "@/lib/hooks/useAccounts";
import { useLive } from "@/lib/hooks/useLive";
import type { NBAActionType } from "@/lib/types";

const PAGE_SIZE = 200; // the most the API returns at once

export default function DashboardPage() {
  const { data, isLoading, error, refetch } = useAccountList(1, PAGE_SIZE);
  const setup = useLive(["setup"], fetchSetup, demoSetup).data;
  const items = data?.items ?? [];
  const urgent = items.filter((a) => a.fatigue_severity === "CRITICAL" || a.fatigue_severity === "HIGH");
  const actions = items.reduce<Partial<Record<NBAActionType, number>>>((counts, a) => {
    if (a.action_type) counts[a.action_type] = (counts[a.action_type] ?? 0) + 1;
    return counts;
  }, {});

  return (
    <Page
      nav="Portfolio Overview"
      title="Revenue"
      accent="Intelligence"
      subtitle="Committee fatigue, intent and the next best action for every target account."
      stats={
        data && [
          { value: data.total, label: "Active accounts" },
          { value: items.filter((a) => a.fatigue_severity === "CRITICAL").length, label: "Critical fatigue" },
          { value: items.filter((a) => (a.intent_score ?? 0) >= 70).length, label: "High intent" },
          { value: actions.COOLDOWN ?? 0, label: "Pause recommended" },
        ]
      }
    >
      {setup && !setup.is_complete && (
        <div style={{ marginBottom: 24 }}>
          <Notice tone="info" title={`${setup.steps.filter((s) => s.state === "DONE").length} of ${setup.steps.length} setup steps are done`}>
            <Link href="/setup">See what is missing →</Link>
          </Notice>
        </div>
      )}
      {error ? (
        <LoadError what="The portfolio" error={error} onRetry={refetch} />
      ) : isLoading || !data ? (
        Array.from({ length: 6 }).map((_, i) => <SkeletonRow key={i} />)
      ) : data.total === 0 ? (
        <Notice tone="info" title="No accounts yet">
          Accounts appear when the first events arrive. <Link href="/setup">Set up your workspace →</Link>
        </Notice>
      ) : (
        <>
          {data.has_next && (
            <div style={{ marginBottom: 24 }}>
              <Notice tone="info" title={`These figures cover the ${items.length} most fatigued of ${data.total} accounts`} />
            </div>
          )}
          <Section eyebrow="Alert registry" title="Accounts requiring" accent="attention" description="High and critical fatigue, highest first.">
            {urgent.length ? <AccountTable items={urgent.slice(0, 10)} /> : <Notice tone="success" title="No account has high or critical fatigue" />}
          </Section>
          <Section eyebrow="Action queue" title="Next best" accent="actions" description="Accounts per recommended action.">
            {Object.keys(actions).length ? (
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 16 }}>
                {(Object.entries(actions) as [NBAActionType, number][]).map(([type, count]) => (
                  <StatCard key={type} label={ACTION_META[type].label} value={count} />
                ))}
              </div>
            ) : (
              <Notice tone="info" title="No recommendations yet">They are computed every hour, after the scores.</Notice>
            )}
          </Section>
        </>
      )}
    </Page>
  );
}
