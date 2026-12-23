"use client";

// BRAND.md: "Account Brief and Agent Settings".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, LoadError, Notice, Section, Select, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchBrief, requestBrief, sendBriefFeedback } from "@/lib/api/agents";
import { demoBrief } from "@/lib/demo/agents";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { AccountBrief as Brief, BriefClaim, BriefProblem } from "@/lib/types";

const text: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 };
const small: React.CSSProperties = { ...text, fontSize: 12, color: "var(--mid)" };
const heading: React.CSSProperties = { ...text, fontWeight: 600, margin: "0 0 6px" };
const list: React.CSSProperties = { ...text, margin: "0 0 18px", paddingLeft: 20, display: "grid", gap: 6 };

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
};
const FAILED: Record<string, string> = {
  STOPPED: "Agents were turned off.",
  BUDGET: "The monthly budget is used up. An admin can change it in Settings.",
  UNAVAILABLE: "The model provider did not answer.",
  UNSUPPORTED: "The text was discarded, because its claims did not match the evidence.",
};

const numberOf = (id: string) => id.replace("E", "");
const day = (at: string) => new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "short" });

function Claims({ title, claims }: { title: string; claims: BriefClaim[] }) {
  if (claims.length === 0) return null;
  return (
    <>
      <h3 style={heading}>{title}</h3>
      <ul style={list}>
        {claims.map((claim) => (
          <li key={claim.text}>
            {claim.text}{" "}
            <span style={small}>
              (
              {claim.evidence.map((id, i) => (
                <span key={id}>
                  {i > 0 && ", "}
                  <a href={`#evidence-${id}`} aria-label={`Evidence ${numberOf(id)}`}>{numberOf(id)}</a>
                </span>
              ))}
              )
            </span>
          </li>
        ))}
      </ul>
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

function Content({ data }: { data: Brief }) {
  const { brief, evidence } = data;
  if (!brief) return null;
  return (
    <Card>
      {brief.status === "insufficient_evidence" && (
        <div style={{ marginBottom: 16 }}>
          <Notice tone="info" title="There is not enough evidence for a brief">More recorded activity is needed for this account.</Notice>
        </div>
      )}
      <Claims title="What changed" claims={brief.changes} />
      <Claims title="Why it matters" claims={brief.importance} />
      {brief.questions.length > 0 && (
        <>
          <h3 style={heading}>Open questions</h3>
          <ul style={list}>{brief.questions.map((q) => <li key={q}>{q}</li>)}</ul>
        </>
      )}
      {evidence.length > 0 && (
        <>
          <h3 style={heading}>Evidence</h3>
          <ol style={{ ...list, ...small }}>
            {evidence.map((e) => (
              <li key={e.id} id={`evidence-${e.id}`} value={Number(numberOf(e.id))}>
                {e.text} · {day(e.at)} · {SOURCES[e.source] ?? e.source}
              </li>
            ))}
          </ol>
        </>
      )}
      <div style={small}>
        {data.model ? `Written by ${data.model}` : "Written without a model"}
        {data.created_at && ` on ${day(data.created_at)}`}
        {data.cost_usd ? ` · $${data.cost_usd.toFixed(2)}` : ""}
      </div>
      {data.run_id && <Feedback key={data.run_id} runId={data.run_id} given={data.my_feedback} />}
    </Card>
  );
}

export function AccountBrief({ domain }: { domain: string }) {
  const { token, isDemo, role } = useSession();
  const [isWaiting, setWaiting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const { data, error, refetch } = useLive(["brief", domain], (t) => fetchBrief(domain, t), demoBrief, isWaiting ? 3000 : undefined);
  const isOpen = data?.state === "queued" || data?.state === "running";
  // Ask again every few seconds only while a request is open
  if (data && isWaiting !== isOpen) setWaiting(isOpen);

  // The feature is off for this installation, or nobody in the workspace turned it on
  if (error instanceof ApiError && error.status === 503) return null;
  if (data && !data.is_enabled && !data.brief) return null;

  async function start() {
    setProblem(null);
    try {
      await requestBrief(domain, token);
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <Section eyebrow="Account brief" title="What changed and" accent="why it matters">
      {error ? (
        <LoadError what="The brief" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <div style={{ display: "grid", gap: 16 }}>
          {!data.brief && !isOpen && data.state !== "failed" && (
            <Notice tone="info" title="No brief yet">A brief summarizes the last 60 days, and every statement links to its evidence.</Notice>
          )}
          {data.state === "failed" && (
            <Notice tone="error" title="The last request did not finish">{FAILED[data.error_code ?? ""] ?? "Try again."}</Notice>
          )}
          {data.brief && data.has_newer_activity && !isOpen && <Notice tone="info" title="There is newer activity than this brief" />}
          <Content data={data} />
          {isOpen && <div role="status" style={small}>The brief is being written.</div>}
          {problem && <Notice tone="error" title="The brief was not requested">{problem}</Notice>}
          {data.is_enabled && allows(role, "seller") && (
            <div>
              <Button variant={data.brief ? "secondary" : "primary"} disabled={isDemo || isOpen} onClick={() => void start()}>
                {data.brief ? "Write a new brief" : "Write a brief"}
              </Button>
            </div>
          )}
        </div>
      )}
    </Section>
  );
}
