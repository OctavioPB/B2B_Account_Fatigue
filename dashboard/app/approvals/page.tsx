"use client";

// BRAND.md: "Agent Results and Approvals".

import Link from "next/link";
import { useState } from "react";
import { REASONS } from "@/components/ActionResponsePanel";
import { KINDS, ProposalCard, plainText } from "@/components/ProposalCard";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, LoadError, Notice, Page, Table, type Tone } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchProposals } from "@/lib/api/agents";
import { demoProposals } from "@/lib/demo/agents";
import { useLive } from "@/lib/hooks/useLive";
import type { Proposal } from "@/lib/types";

const REFRESH = 30_000;
const STATES: Record<Proposal["state"], [Tone, string]> = {
  waiting_approval: ["info", "waiting"],
  approved: ["info", "approved"],
  done: ["success", "done"],
  rejected: ["neutral", "rejected"],
  expired: ["neutral", "expired"],
  failed: ["error", "failed"],
};

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

function State({ proposal: p }: { proposal: Proposal }) {
  const [tone, label] = STATES[p.state];
  return (
    <>
      <Badge tone={tone}>{label}</Badge>
      {p.result.error && <div style={{ fontSize: 12, marginTop: 6 }}>{p.result.error}</div>}
    </>
  );
}

function History({ proposals }: { proposals: Proposal[] }) {
  if (proposals.length === 0) return <Notice tone="info" title="Nothing was proposed yet" />;
  return (
    <Table
      label="Decided proposals"
      head={["Kind", "Account", "State", "Reason", "By", "Time", ""]}
      rows={proposals.map((p) => {
        const copy = p.state === "done" ? plainText(p) : null;
        return {
          key: p.id,
          cells: [
            KINDS[p.kind],
            p.account_domain ? <Link key="a" href={`/accounts/${encodeURIComponent(p.account_domain)}`}>{p.account_domain}</Link> : "—",
            <State key="s" proposal={p} />,
            p.reason ? REASONS[p.reason] : "—",
            p.decided_by ?? "—",
            when(p.decided_at ?? p.created_at),
            copy ? <Button key="c" variant="secondary" onClick={() => void navigator.clipboard.writeText(copy)}>Copy</Button> : null,
          ],
        };
      })}
    />
  );
}

export default function ApprovalsPage() {
  const [isHistory, setHistory] = useState(false);
  const { data, error, refetch } = useLive(["proposals", isHistory], (t) => fetchProposals(isHistory, t), () => demoProposals(isHistory), REFRESH);
  const isOff = error instanceof ApiError && error.status === 503;

  return (
    <Page nav="Approvals" title="Waiting for" accent="your decision" subtitle="Nothing here happens until a person approves it.">
      {isOff ? (
        <Notice tone="info" title="Agent workflows are not enabled for this installation">Set FEATURE_AGENT_WORKFLOWS=true to use them.</Notice>
      ) : (
        <>
          <div style={{ display: "flex", gap: 10, marginBottom: 24 }}>
            <Button variant={isHistory ? "secondary" : "primary"} aria-pressed={!isHistory} onClick={() => setHistory(false)}>Waiting</Button>
            <Button variant={isHistory ? "primary" : "secondary"} aria-pressed={isHistory} onClick={() => setHistory(true)}>Decided</Button>
          </div>
          {error ? (
            <LoadError what="The approvals" error={error} onRetry={refetch} />
          ) : !data ? (
            <SkeletonCard />
          ) : isHistory ? (
            <History proposals={data.filter((p) => p.state !== "waiting_approval")} />
          ) : data.length === 0 ? (
            <Notice tone="success" title="Nothing is waiting for a decision" />
          ) : (
            <div style={{ display: "grid", gap: 20 }}>
              {data.map((p) => <ProposalCard key={p.id} proposal={p} onChange={refetch} />)}
            </div>
          )}
        </>
      )}
    </Page>
  );
}
