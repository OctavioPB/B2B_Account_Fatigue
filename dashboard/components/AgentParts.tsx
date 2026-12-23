"use client";

// BRAND.md: "Account Brief and Agent Settings" and "Agent Results and Approvals".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, LoadError, Notice, Select, errorText } from "@/components/ui";
import { sendBriefFeedback } from "@/lib/api/agents";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { AgentEvidence, AgentRun, BriefClaim, BriefProblem, Role } from "@/lib/types";

export const text: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 };
export const small: React.CSSProperties = { ...text, fontSize: 12, color: "var(--mid)" };
export const heading: React.CSSProperties = { ...text, fontWeight: 600, margin: "0 0 6px" };
export const list: React.CSSProperties = { ...text, margin: "0 0 18px", paddingLeft: 20, display: "grid", gap: 6 };

const PROBLEMS: Record<BriefProblem, string> = {
  WRONG: "Something is wrong",
  NOTHING_NEW: "Nothing new",
  MISSING: "Something is missing",
  UNCLEAR: "Hard to understand",
};
const SOURCES: Record<string, string> = {
  fct_outreach_touch: "contact history",
  committee_members: "buying committee",
  deals: "CRM deal",
  account_fatigue_scores: "fatigue score",
  account_scores: "intent and churn scores",
  account_cooldowns: "pause",
  next_best_actions: "recommendation",
  nba_events: "responses to recommendations",
  raw_web_pageviews: "website visits",
  approved_content: "approved content",
  import_progress: "import",
  imports: "import",
  resolution_quarantine: "signals without a company",
};
const FAILED: Record<string, string> = {
  STOPPED: "Agents were turned off.",
  BUDGET: "The monthly budget is used up. An admin can change it in Settings.",
  UNAVAILABLE: "The model provider did not answer.",
  LEVEL: "An admin has not allowed this in Settings.",
  LIMIT: "It took too long.",
  UNSUPPORTED: "The text was discarded, because its claims did not match the evidence or broke a rule.",
};

const numberOf = (id: string) => id.replace("E", "");
export const day = (at: string) => new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "short" });

/** Links to the numbered evidence of the same result. `scope` keeps the ids unique on a page. */
export function References({ ids, scope }: { ids: string[]; scope: string }) {
  if (ids.length === 0) return null;
  return (
    <span style={small}>
      (
      {ids.map((id, i) => (
        <span key={id}>
          {i > 0 && ", "}
          <a href={`#${scope}-${id}`} aria-label={`Evidence ${numberOf(id)}`}>{numberOf(id)}</a>
        </span>
      ))}
      )
    </span>
  );
}

export function Claims({ title, claims, scope, empty }: { title: string; claims: BriefClaim[]; scope: string; empty?: string }) {
  if (claims.length === 0 && !empty) return null;
  return (
    <>
      <h3 style={heading}>{title}</h3>
      {claims.length === 0 && <p style={{ ...small, margin: "0 0 18px" }}>{empty}</p>}
      <ul style={list}>
        {claims.map((claim) => (
          <li key={claim.text}>
            {claim.text} <References ids={claim.evidence} scope={scope} />
          </li>
        ))}
      </ul>
    </>
  );
}

export function Lines({ title, lines }: { title: string; lines: string[] }) {
  if (lines.length === 0) return null;
  return (
    <>
      <h3 style={heading}>{title}</h3>
      <ul style={list}>{lines.map((line) => <li key={line}>{line}</li>)}</ul>
    </>
  );
}

export function EvidenceList({ evidence, scope }: { evidence: AgentEvidence[]; scope: string }) {
  if (evidence.length === 0) return null;
  return (
    <>
      <h3 style={heading}>Evidence</h3>
      <ol style={{ ...list, ...small }}>
        {evidence.map((e) => (
          <li key={e.id} id={`${scope}-${e.id}`} value={Number(numberOf(e.id))}>
            {e.text} · {day(e.at)} · {SOURCES[e.source] ?? e.source}
          </li>
        ))}
      </ol>
    </>
  );
}

/** Who wrote it, what it cost, and whether it helped. */
export function RunFooter({ run }: { run: AgentRun }) {
  return (
    <>
      <div style={small}>
        {run.model ? `Written by ${run.model}` : "Written without a model"}
        {run.created_at && ` on ${day(run.created_at)}`}
        {run.cost_usd ? ` · $${run.cost_usd.toFixed(2)}` : ""}
      </div>
      {run.run_id && <Feedback key={run.run_id} runId={run.run_id} given={run.my_feedback} />}
    </>
  );
}

function Feedback({ runId, given }: { runId: string; given: boolean | null }) {
  const { token, isDemo } = useSession();
  const [answer, setAnswer] = useState(given);
  const [isAsking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function send(isUseful: boolean, reason?: BriefProblem) {
    setProblem(null);
    try {
      if (!isDemo) await sendBriefFeedback(runId, { is_useful: isUseful, reason }, token);
      setAnswer(isUseful);
      setAsking(false);
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 10, marginTop: 16 }}>
      <div style={{ ...small, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        {answer === null ? "Was this useful?" : `You answered: ${answer ? "useful" : "not useful"}`}
        <Button variant="secondary" onClick={() => void send(true)}>Yes</Button>
        <Button variant="secondary" aria-expanded={isAsking} onClick={() => setAsking(!isAsking)}>No</Button>
      </div>
      {isAsking && (
        <Select
          label="What was the problem?"
          value=""
          onChange={(e) => void send(false, e.target.value as BriefProblem)}
          options={[{ value: "", label: "Choose a reason" }, ...Object.entries(PROBLEMS).map(([value, label]) => ({ value, label }))]}
        />
      )}
      {problem && <Notice tone="error" title="The answer was not saved">{problem}</Notice>}
    </div>
  );
}

/** Loads a result, and asks again every few seconds only while a request is open. */
export function useRun<T extends AgentRun>(key: readonly unknown[], load: (token: string) => Promise<T>, sample: () => T, request: (token: string) => Promise<unknown>) {
  const { token } = useSession();
  const [isWaiting, setWaiting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const { data, error, refetch } = useLive(key, load, sample, isWaiting ? 3000 : undefined);
  const isOpen = data?.state === "queued" || data?.state === "running";
  if (data && isWaiting !== isOpen) setWaiting(isOpen);

  async function start() {
    setProblem(null);
    try {
      await request(token);
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }
  return { data, error, refetch, isOpen, problem, start };
}

/** The states around a result: loading, never requested, being written, failed and outdated. */
export function RunView<T extends AgentRun>({
  run: { data, error, refetch, isOpen, problem, start },
  what,
  intro,
  hasResult,
  needs = "seller",
  verb = ["Write", "written"],
  children,
}: {
  run: ReturnType<typeof useRun<T>>;
  what: string;
  intro: string;
  hasResult: boolean;
  needs?: Role;
  verb?: [string, string];
  children: React.ReactNode;
}) {
  const { isDemo, role } = useSession();
  if (error) return <LoadError what={`The ${what}`} error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  return (
    <div style={{ display: "grid", gap: 16 }}>
      {!hasResult && !isOpen && data.state !== "failed" && <Notice tone="info" title={`No ${what} yet`}>{intro}</Notice>}
      {data.state === "failed" && (
        <Notice tone="error" title="The last request did not finish">{FAILED[data.error_code ?? ""] ?? "Try again."}</Notice>
      )}
      {hasResult && data.has_newer_activity && !isOpen && <Notice tone="info" title={`There is newer activity than this ${what}`} />}
      {children}
      {isOpen && <div role="status" style={small}>{`The ${what} is being ${verb[1]}.`}</div>}
      {problem && <Notice tone="error" title={`The ${what} was not requested`}>{problem}</Notice>}
      {!data.is_enabled && <div style={small}>An admin has not allowed new ones in Settings.</div>}
      {data.is_enabled && allows(role, needs) && (
        <div>
          <Button variant={hasResult ? "secondary" : "primary"} disabled={isDemo || isOpen} onClick={() => void start()}>
            {`${verb[0]} ${hasResult ? "a new" : /^[aeiou]/.test(what) ? "an" : "a"} ${what}`}
          </Button>
        </div>
      )}
    </div>
  );
}
