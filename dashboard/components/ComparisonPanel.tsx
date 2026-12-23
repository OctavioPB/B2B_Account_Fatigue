"use client";

// BRAND.md: "Messages, Agents and Comparison".

import Link from "next/link";
import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, Field, LoadError, Notice, Select, errorText } from "@/components/ui";
import { endComparison, fetchComparison, startComparison } from "@/lib/api/governor";
import { demoComparison } from "@/lib/demo/value";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { GovernorMode } from "@/lib/types";

export function ComparisonPanel({ mode }: { mode: GovernorMode }) {
  const { token, isDemo, role } = useSession();
  const canEdit = allows(role, "admin");
  const { data, error, refetch } = useLive(["governor", "comparison"], fetchComparison, demoComparison);
  const [name, setName] = useState("Pilot");
  const [share, setShare] = useState("0.5");
  const [isEnding, setEnding] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  if (error) return <LoadError what="The comparison" error={error} onRetry={refetch} />;
  if (data === undefined) return <SkeletonCard />;

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
      setEnding(false);
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <Card>
      <div style={{ display: "grid", gap: 16, fontFamily: "var(--fb)", fontSize: 13 }}>
        {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
        {data ? (
          <>
            <div>
              <strong style={{ fontWeight: 600 }}>{data.name}</strong>, started by {data.created_by} on {new Date(data.started_at).toLocaleDateString()}.{" "}
              {data.treatment} accounts with limits and {data.control} without. Results are in the <Link href="/value">value ledger</Link>.
            </div>
            {mode !== "enforce" && <Notice tone="info" title="Both groups are treated the same until limits are enforced" />}
            {canEdit &&
              (isEnding ? (
                <Notice tone="warning" title="End the comparison?">
                  The limits then apply to every account, and the groups can no longer be compared.
                  <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
                    <Button variant="danger" disabled={isDemo} onClick={() => void run(() => endComparison(token))}>End it</Button>
                    <Button variant="secondary" onClick={() => setEnding(false)}>Keep it</Button>
                  </div>
                </Notice>
              ) : (
                <div><Button variant="secondary" onClick={() => setEnding(true)}>End comparison</Button></div>
              ))}
          </>
        ) : mode === "enforce" ? (
          <Notice tone="info" title="No comparison is running">A comparison must start before limits are enforced.</Notice>
        ) : !canEdit ? (
          <Notice tone="info" title="No comparison is running" />
        ) : (
          <>
            <Notice tone="info" title="Each account gets a group at random, and keeps it">
              Accounts without limits work as before. They have no outreach status in HubSpot. Opt-outs apply to everybody.
            </Notice>
            <div style={{ display: "flex", gap: 12, alignItems: "end", flexWrap: "wrap" }}>
              <Field label="Name" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
              <Select
                label="Accounts without limits"
                value={share}
                onChange={(e) => setShare(e.target.value)}
                options={[["0.5", "Half without limits"], ["0.3", "30% without limits"], ["0.2", "20% without limits"]].map(([value, label]) => ({ value, label }))}
              />
              <Button disabled={isDemo || !name.trim()} onClick={() => void run(() => startComparison({ name, control_share: Number(share) }, token))}>
                Start comparison
              </Button>
            </div>
          </>
        )}
      </div>
    </Card>
  );
}
