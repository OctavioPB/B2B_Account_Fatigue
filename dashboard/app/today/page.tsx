"use client";

// The start page: one list of what waits for a person, and one decision at a time.

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ActionDecision } from "@/components/ActionDecision";
import { ACTION_META } from "@/components/NBAActionCard";
import { KINDS, ProposalCard } from "@/components/ProposalCard";
import { SkeletonRow } from "@/components/SkeletonCard";
import { Button, LoadError, Notice, Shell } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchProposals } from "@/lib/api/agents";
import { demoProposals } from "@/lib/demo/agents";
import { useAccountList } from "@/lib/hooks/useAccounts";
import { useLive } from "@/lib/hooks/useLive";
import { buildInbox, nextOpen, type Answered, type InboxItem } from "@/lib/inbox";
import type { AccountListItem, ResponseType } from "@/lib/types";

const MOST_ACCOUNTS = 200; // the most the API returns at once
const STEP = 12;
const REFRESH = 60_000;
const ANSWERS: Record<ResponseType, string> = { ACCEPTED: "Accepted", CHANGED: "Changed", REJECTED: "Rejected", EXECUTED: "Done" };

function describe(item: InboxItem, accounts: AccountListItem[]): { name: string; what: string; tag: string } {
  if (item.kind === "proposal") {
    const { account_domain, kind, state } = item.proposal;
    const name = accounts.find((a) => a.domain === account_domain)?.display_name ?? account_domain ?? "Workspace";
    return { name, what: KINDS[kind], tag: state === "approved" ? "Approved" : "Approval" };
  }
  const { display_name, domain, action_type, fatigue_score } = item.account;
  return { name: display_name ?? domain, what: ACTION_META[action_type].label, tag: fatigue_score === null ? "" : `Fatigue ${Math.round(fatigue_score)}` };
}

export default function TodayPage() {
  const accounts = useAccountList(1, MOST_ACCOUNTS);
  const proposals = useLive(["proposals", false], (t) => fetchProposals(false, t), () => demoProposals(false), REFRESH);
  const [answered, setAnswered] = useState<Record<string, Answered>>({});
  const [selected, setSelected] = useState<string>();
  const [isReading, setReading] = useState(false);
  const [shown, setShown] = useState(STEP);
  const title = useRef<HTMLHeadingElement>(null);

  // Agents are optional. Without them the list has only recommendations
  const isAgentsOff = proposals.error instanceof ApiError && proposals.error.status === 503;
  const isReady = accounts.data && (proposals.data || proposals.error);
  const items = isReady ? buildInbox(accounts.data!.items, proposals.data ?? [], answered) : [];
  const open = items.filter((i) => !answered[i.key]).length;
  const current = items.find((i) => i.key === selected) ?? nextOpen(items, undefined, answered) ?? items[0];
  const next = nextOpen(items, current?.key, answered);

  // Only after a choice of the reader, never when the page opens
  useEffect(() => {
    if (isReading) title.current?.focus();
  }, [isReading, selected]);

  function pick(key: string) {
    setSelected(key);
    setReading(true);
    // A list that grew by "Next" must still show the item
    setShown((n) => Math.max(n, items.findIndex((i) => i.key === key) + 1));
  }

  if (!isReady || items.length === 0) {
    return (
      <Shell>
        <main id="content" className="ui-page">
          <h1 className="ui-page-title" style={{ marginBottom: 24 }}>Today</h1>
          {accounts.error ? (
            <LoadError what="Your decisions" error={accounts.error} onRetry={accounts.refetch} />
          ) : !isReady ? (
            Array.from({ length: 6 }).map((_, i) => <SkeletonRow key={i} />)
          ) : (
            <div style={{ display: "grid", gap: 16 }}>
              {proposals.error && !isAgentsOff ? <LoadError what="The approvals" error={proposals.error} onRetry={proposals.refetch} /> : null}
              {accounts.data!.total === 0 ? (
                <Notice tone="info" title="No accounts yet">
                  Decisions appear when the first events arrive. <Link href="/setup">Set up your workspace →</Link>
                </Notice>
              ) : (
                <Notice tone="success" title="Nothing waits for a decision">
                  Recommendations are computed every hour. <Link href="/accounts">See all accounts →</Link>
                </Notice>
              )}
            </div>
          )}
        </main>
      </Shell>
    );
  }

  return (
    <Shell>
      <main id="content" className="ui-inbox" data-reading={isReading}>
        <section className="ui-inbox-list" aria-label="Decisions">
          <h1 aria-live="polite">{open === 0 ? "All done" : `${open} ${open === 1 ? "decision waits" : "decisions wait"} for you`}</h1>
          <p style={{ margin: "4px 0 0", color: "#33475c" }}>
            Most urgent first{accounts.data!.has_next && `, from the ${accounts.data!.items.length} most fatigued of ${accounts.data!.total} accounts`}
          </p>
          {proposals.error && !isAgentsOff ? (
            <div style={{ marginTop: 16 }}><LoadError what="The approvals" error={proposals.error} onRetry={proposals.refetch} /></div>
          ) : null}
          <ul className="ui-inbox-items">
            {items.slice(0, shown).map((item) => {
              const { name, what, tag } = describe(item, accounts.data!.items);
              const answer = answered[item.key]?.response.event_type;
              return (
                <li key={item.key}>
                  <button type="button" aria-current={item === current ? "true" : undefined} onClick={() => pick(item.key)}>
                    <span style={{ minWidth: 0 }}><strong>{name}</strong><small>{what}</small></span>
                    <span className="ui-inbox-tag">{answer ? ANSWERS[answer] : tag}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          {items.length > shown && (
            <div style={{ marginTop: 14 }}><Button variant="secondary" onClick={() => setShown(shown + STEP)}>{`Show ${Math.min(STEP, items.length - shown)} more`}</Button></div>
          )}
        </section>

        {current && (
          <section className="ui-inbox-detail" aria-label="Decision">
            <div>
              <button type="button" className="ui-btn ui-btn-secondary ui-inbox-back" onClick={() => setReading(false)}>← All decisions</button>
              {current.kind === "action" ? (
                <ActionDecision
                  key={current.key}
                  item={current}
                  response={answered[current.key]?.response}
                  titleRef={title}
                  onAnswer={(response) => {
                    // Stay on this item. Without a selection the page would jump to the next one
                    setSelected(current.key);
                    setAnswered((all) => ({ ...all, [current.key]: { item: current, response } }));
                    accounts.refetch();
                  }}
                />
              ) : (
                <>
                  <div style={{ color: "var(--mid)" }}>Prepared by an agent. Nothing happens until a person approves it.</div>
                  <h2 ref={title} tabIndex={-1} className="ui-decision-title" style={{ marginBottom: 20 }}>{KINDS[current.proposal.kind]}</h2>
                  <ProposalCard key={current.key} proposal={current.proposal} onChange={proposals.refetch} />
                </>
              )}
              {next && (answered[current.key] || current.kind === "proposal") && (
                <div style={{ marginTop: 20 }}>
                  <Button variant={answered[current.key] ? "primary" : "secondary"} onClick={() => pick(next.key)}>Next decision →</Button>
                </div>
              )}
            </div>
          </section>
        )}
      </main>
    </Shell>
  );
}
