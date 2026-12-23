"use client";

// BRAND.md: "Agent Results and Approvals".

import Link from "next/link";
import { useState } from "react";
import { Claims, EvidenceList, Lines, References, RunFooter, RunView, day, heading, list, small, text, useRun } from "@/components/AgentParts";
import { Button, Card, Notice, Section, Select, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchWorkflow, requestWorkflow, saveConclusion, type AccountWorkflow } from "@/lib/api/agents";
import { demoCoverage, demoDraft, demoKit, demoReview } from "@/lib/demo/agents";
import { useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { AgentRun, Coverage, DealCause, DealDecision, DealReview, LossReason, PreparedText } from "@/lib/types";

const CAUSES: Record<DealCause, string> = {
  TOO_MANY_CONTACTS: "Too many contacts",
  SPONSOR_SILENT: "The sponsor is silent",
  OPT_OUT: "Someone opted out",
  DEAL_DELAYED: "The deal is delayed",
  FEW_CONTACTS_KNOWN: "Few people are known",
  LOW_INTEREST: "Low interest",
  NO_REAL_PROBLEM: "No real problem",
  OTHER: "Another cause",
};
const DECISIONS: Record<DealDecision, string> = {
  CONTINUE: "Continue as planned",
  CHANGE_APPROACH: "Change the approach",
  PAUSE: "Pause the outreach",
  CLOSE_LOST: "Close the deal as lost",
};
const LOSSES: Record<LossReason, string> = {
  NO_BUDGET: "No budget",
  COMPETITOR: "Chose a competitor",
  NO_DECISION: "No decision was made",
  SPONSOR_LEFT: "The sponsor left",
  TIMING: "Wrong time",
  PRODUCT_FIT: "The product does not fit",
  TOO_MUCH_CONTACT: "Too much contact",
  OTHER: "Another reason",
};
const choices = <K extends string>(labels: Record<K, string>, first: string) => [
  { value: "", label: first },
  ...Object.entries<string>(labels).map(([value, label]) => ({ value, label })),
];

function useWorkflow<T extends AgentRun>(domain: string, workflow: AccountWorkflow, sample: () => T) {
  return useRun(
    ["agent", workflow, domain],
    (t) => fetchWorkflow<T>(domain, workflow, t),
    sample,
    (t) => requestWorkflow(domain, workflow, t),
  );
}

const inbox = <Link href="/approvals">Open the approvals</Link>;

function ConclusionForm({ review, onSaved }: { review: DealReview; onSaved: () => void }) {
  const { token, isDemo } = useSession();
  const [decision, setDecision] = useState<DealDecision | "">("");
  const [cause, setCause] = useState<DealCause | "">("");
  const [loss, setLoss] = useState<LossReason | "">("");
  const [problem, setProblem] = useState<string | null>(null);
  const isLost = decision === "CLOSE_LOST";

  async function save() {
    if (!review.run_id || !decision || !cause) return;
    setProblem(null);
    try {
      await saveConclusion(review.run_id, { decision, cause, loss_reason: isLost && loss ? loss : null }, token);
      setDecision("");
      onSaved();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 10 }}>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        <Select label="Decision" value={decision} onChange={(e) => setDecision(e.target.value as DealDecision)} options={choices(DECISIONS, "Decision")} />
        <Select label="Main cause" value={cause} onChange={(e) => setCause(e.target.value as DealCause)} options={choices(CAUSES, "Main cause")} />
        {isLost && <Select label="Loss reason" value={loss} onChange={(e) => setLoss(e.target.value as LossReason)} options={choices(LOSSES, "Loss reason")} />}
        <Button disabled={isDemo || !decision || !cause || (isLost && !loss)} onClick={() => void save()}>Save the decision</Button>
      </div>
      {problem && <Notice tone="error" title="The decision was not saved">{problem}</Notice>}
    </div>
  );
}

function ReviewContent({ data, onSaved }: { data: DealReview; onSaved: () => void }) {
  const { role } = useSession();
  const { output, conclusion } = data;
  if (!output) return null;
  return (
    <Card>
      {output.status === "insufficient_evidence" && (
        <div style={{ marginBottom: 16 }}>
          <Notice tone="info" title="There is not enough evidence to compare explanations">The questions below are what the meeting needs to find out.</Notice>
        </div>
      )}
      {output.explanations.map((e) => {
        const isLikely = e.cause === output.most_likely;
        return (
          <div key={e.cause} style={{ borderLeft: `3px solid ${isLikely ? "var(--gold)" : "var(--primary-10)"}`, paddingLeft: 18, marginBottom: 20 }}>
            <h3 style={{ ...heading, fontSize: 14 }}>
              {CAUSES[e.cause]}
              {isLikely && <span style={{ ...small, marginLeft: 10 }}>Most likely</span>}
            </h3>
            <p style={{ ...text, margin: "0 0 12px" }}>{e.statement}</p>
            <Claims title="For" claims={e.evidence_for} scope="review" empty="Nothing found" />
            <Claims title="Against" claims={e.evidence_against} scope="review" empty="Nothing found" />
            <p style={{ ...text, margin: 0 }}><strong style={{ fontWeight: 600 }}>What would settle it:</strong> {e.settled_by}</p>
          </div>
        );
      })}
      {output.explanations.length > 0 && output.most_likely === "UNCLEAR" && (
        <p style={{ ...text, margin: "0 0 18px" }}>The evidence does not favor one explanation.</p>
      )}
      <Lines title="Missing information" lines={output.missing} />
      <Lines title="Agenda" lines={output.agenda} />
      <EvidenceList evidence={data.evidence} scope="review" />
      <h3 style={heading}>What did the meeting decide?</h3>
      {conclusion && (
        <p style={{ ...text, margin: "0 0 10px" }}>
          {DECISIONS[conclusion.decision]}. Main cause: {CAUSES[conclusion.cause].toLowerCase()}
          {conclusion.loss_reason ? `. Loss reason: ${LOSSES[conclusion.loss_reason].toLowerCase()}` : ""}. Saved by {conclusion.actor}, {day(conclusion.created_at)}
        </p>
      )}
      {allows(role, "seller") ? <ConclusionForm review={data} onSaved={onSaved} /> : !conclusion && <p style={small}>Nothing is recorded yet.</p>}
      <div style={{ marginTop: 18 }}><RunFooter run={data} /></div>
    </Card>
  );
}

function Review({ domain }: { domain: string }) {
  const run = useWorkflow<DealReview>(domain, "deal-review", demoReview);
  return (
    <RunView run={run} what="deal review" hasResult={Boolean(run.data?.output)} intro="It compares explanations with the evidence for and against each one, and suggests an agenda.">
      {run.data && <ReviewContent data={run.data} onSaved={run.refetch} />}
    </RunView>
  );
}

function Committee({ domain }: { domain: string }) {
  const run = useWorkflow<Coverage>(domain, "committee-coverage", demoCoverage);
  const output = run.data?.output;
  const people = (title: string, found: { role: string; member_id: string; evidence: string[] }[]) =>
    found.length > 0 && (
      <>
        <h3 style={heading}>{title}</h3>
        <ul style={list}>
          {found.map((p) => <li key={p.member_id}>{p.role} <References ids={p.evidence} scope="coverage" /></li>)}
        </ul>
      </>
    );
  return (
    <RunView run={run} what="committee check" verb={["Start", "done"]} hasResult={Boolean(output)} intro="It looks for missing departments, silent senior people and addresses that no longer work.">
      {run.data && output && (
        <Card>
          {output.known === 0 ? (
            <Notice tone="info" title="Nobody is known at this account" />
          ) : (
            <>
              <p style={{ ...text, margin: "0 0 18px" }}>
                {`${output.known} ${output.known === 1 ? "person is" : "people are"} known.`}
                {!output.has_senior && " None of them is an executive or a director."}
              </p>
              <Lines title="Departments without a known person" lines={output.missing_departments} />
              {people("Senior people who do not answer", output.silent)}
              {people("Addresses that no longer work", output.unreachable)}
              {output.unreachable.length > 0 && <p style={{ ...text, margin: "0 0 18px" }}>Proposed changes wait for a decision. {inbox}</p>}
              {output.missing_departments.length + output.silent.length + output.unreachable.length === 0 && (
                <div style={{ marginBottom: 18 }}><Notice tone="success" title="No gap was found" /></div>
              )}
            </>
          )}
          <EvidenceList evidence={run.data.evidence} scope="coverage" />
          <RunFooter run={run.data} />
        </Card>
      )}
    </RunView>
  );
}

function Prepared({ domain, workflow, what, intro, sample }: { domain: string; workflow: AccountWorkflow; what: string; intro: string; sample: () => PreparedText }) {
  const run = useWorkflow<PreparedText>(domain, workflow, sample);
  const output = run.data?.output;
  const about = output?.role ?? output?.roles?.join(", ");
  return (
    <RunView run={run} what={what} hasResult={Boolean(output)} intro={intro}>
      {run.data && output && (
        <Card>
          <div style={{ marginBottom: 16 }}>
            {output.status === "ok" ? (
              <Notice tone="info" title={`The ${what} is ready${about ? `, for: ${about}` : ""}`}>A person has to approve it before anyone uses it. {inbox}</Notice>
            ) : output.status === "nobody_reachable" ? (
              <Notice tone="info" title="Nobody can be written to">Everyone known here opted out, has an address that does not work, or was contacted recently.</Notice>
            ) : (
              <Notice tone="info" title={`There is not enough material for ${what === "email draft" ? "an email draft" : `a ${what}`}`}>
                {workflow === "consensus-kit" ? "Add approved content in Settings." : "An email needs something that you already shared, such as a meeting or a reply."}
              </Notice>
            )}
          </div>
          <RunFooter run={run.data} />
        </Card>
      )}
    </RunView>
  );
}

const TABS = {
  review: { label: "Deal review", render: (domain: string) => <Review domain={domain} /> },
  committee: { label: "Committee", render: (domain: string) => <Committee domain={domain} /> },
  draft: {
    label: "Email draft",
    render: (domain: string) => (
      <Prepared domain={domain} workflow="re-engagement" what="email draft" sample={demoDraft} intro="One short email to a person who stopped answering, based only on what you shared with them." />
    ),
  },
  kit: {
    label: "Consensus kit",
    render: (domain: string) => (
      <Prepared domain={domain} workflow="consensus-kit" what="consensus kit" sample={demoKit} intro="One summary for the whole committee and a short part per role, from content that your company approved." />
    ),
  },
};
type Tab = keyof typeof TABS;

export function AgentWork({ domain }: { domain: string }) {
  const [tab, setTab] = useState<Tab>("review");
  // The same request as in the first tab. It also tells if agents are off
  const { data, error } = useWorkflow<DealReview>(domain, "deal-review", demoReview);
  if (error instanceof ApiError && error.status === 503) return null;
  if (data && !data.is_enabled && !data.output) return null;

  return (
    <Section eyebrow="Agents" title="Prepared for" accent="your decision">
      <div role="tablist" aria-label="Prepared work" style={{ display: "flex", gap: 24, borderBottom: "1px solid var(--primary-10)", marginBottom: 20, overflowX: "auto" }}>
        {Object.entries(TABS).map(([key, { label }]) => {
          const isActive = key === tab;
          return (
            <button
              key={key}
              role="tab"
              aria-selected={isActive}
              onClick={() => setTab(key as Tab)}
              style={{ ...text, background: "none", border: "none", borderBottom: `2px solid ${isActive ? "var(--gold)" : "transparent"}`, marginBottom: -1, padding: "10px 0", color: isActive ? "var(--primary)" : "var(--mid)", fontWeight: isActive ? 600 : 400, cursor: "pointer", whiteSpace: "nowrap" }}
            >
              {label}
            </button>
          );
        })}
      </div>
      <div role="tabpanel" aria-label={TABS[tab].label}>{TABS[tab].render(domain)}</div>
    </Section>
  );
}
