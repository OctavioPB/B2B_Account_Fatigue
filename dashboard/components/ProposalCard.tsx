"use client";

import Link from "next/link";
import { useState } from "react";
import { REASONS } from "@/components/ActionResponsePanel";
import { Claims, EvidenceList, Lines, day, heading, small, text } from "@/components/AgentParts";
import { Badge, Button, Card, Field, Notice, Select, errorText } from "@/components/ui";
import { approveProposal, closeMessage, editProposal, rejectProposal } from "@/lib/api/agents";
import { useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { KitPiece, Proposal, ProposalKind, RejectionReason, Role } from "@/lib/types";

export const KINDS: Record<ProposalKind, string> = {
  CRM_TASK: "CRM task",
  COMMITTEE_UPDATE: "Committee change",
  MESSAGE_DRAFT: "Email draft",
  CONTENT_KIT: "Consensus kit",
  DATA_FIX: "Data correction",
  PLAYBOOK_CHANGE: "Playbook change",
};

/** What a higher value means for accounts. A lower value means the opposite. */
const SETTINGS: Record<string, { name: string; up: string; down: string }> = {
  "fatigue_thresholds.medium": { name: "Medium fatigue starts at", up: "More accounts can be contacted without caution.", down: "Fewer accounts can be contacted without caution." },
  "fatigue_thresholds.high": { name: "High fatigue starts at", up: "Pauses start later, so protection is weaker.", down: "Pauses start earlier." },
  "churn_thresholds.medium": { name: "Medium churn risk starts at", up: "Fewer accounts are contacted again because of churn risk.", down: "More accounts are contacted again because of churn risk." },
  "churn_thresholds.high": { name: "High churn risk starts at", up: "Executives are asked later.", down: "Executives are asked earlier." },
  high_intent_score: { name: "High intent starts at", up: "Fewer accounts count as ready to buy.", down: "More accounts count as ready to buy." },
};

const NEEDS: Partial<Record<ProposalKind, Role>> = { DATA_FIX: "admin", PLAYBOOK_CHANGE: "revops" };

const time = (iso: string) => new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
const area: React.CSSProperties = { ...text, width: "100%", boxSizing: "border-box", border: "1px solid #b9c5d3", borderRadius: 8, padding: "10px 12px", backgroundColor: "#ffffff" };

function approveLabel(p: Proposal): string {
  if (p.kind === "CRM_TASK") return "Approve and create the task";
  if (p.kind === "MESSAGE_DRAFT") return "Approve to send";
  if (p.kind === "PLAYBOOK_CHANGE") return "Approve and save a new version";
  if (p.kind === "DATA_FIX") return "Approve and import again";
  if (p.kind === "COMMITTEE_UPDATE") return p.content.change === "DEACTIVATE" ? "Approve and mark as unreachable" : "Approve and mark as reachable";
  return "Approve";
}

/** The text that a person copies to an email or a document. */
export function plainText(p: Proposal): string | null {
  if (p.kind === "MESSAGE_DRAFT") return `${p.content.subject}\n\n${p.content.body}`;
  if (p.kind !== "CONTENT_KIT") return null;
  const points = (claims: { text: string }[]) => claims.map((c) => `- ${c.text}`).join("\n");
  return [`Summary\n${points(p.content.summary)}`, ...p.content.pieces.map((piece) => `For: ${piece.role}\n${points(piece.points)}`)].join("\n\n");
}

export function ProposalText({ proposal: p, scope }: { proposal: Proposal; scope: string }) {
  switch (p.kind) {
    case "CRM_TASK":
      return <Lines title={p.content.title} lines={p.content.items} />;
    case "MESSAGE_DRAFT":
      return (
        <div style={{ marginBottom: 18 }}>
          <div style={small}>To: {p.content.role}</div>
          <h3 style={{ ...heading, margin: "6px 0 10px" }}>{p.content.subject}</h3>
          <div style={{ ...text, whiteSpace: "pre-wrap" }}>{p.content.body}</div>
        </div>
      );
    case "COMMITTEE_UPDATE":
      return (
        <p style={{ ...text, margin: "0 0 18px" }}>
          {p.content.change === "DEACTIVATE"
            ? `Mark this person as unreachable: ${p.content.role}. Scores and recommendations then leave them out.`
            : `Mark this person as reachable again: ${p.content.role}.`}
        </p>
      );
    case "CONTENT_KIT":
      return (
        <>
          <Claims title="Summary for everyone" claims={p.content.summary} scope={scope} />
          {p.content.pieces.map((piece) => <Claims key={piece.role} title={`For: ${piece.role}`} claims={piece.points} scope={scope} />)}
        </>
      );
    case "PLAYBOOK_CHANGE": {
      const c = p.content;
      const setting = SETTINGS[c.path];
      return (
        <>
          <p style={{ ...text, margin: "0 0 10px" }}>
            {setting?.name ?? c.path} <strong style={{ fontWeight: 600 }}>{c.after}</strong> instead of {c.before}. {c.after > c.before ? setting?.up : setting?.down}
          </p>
          <p style={{ ...text, margin: "0 0 18px" }}>
            Of {c.decisions} answered recommendations, {c.rejected_avoided} that people rejected and {c.accepted_lost} that they accepted would have been different. This does not show what would have happened next.
          </p>
        </>
      );
    }
    case "DATA_FIX":
      return <p style={{ ...text, margin: "0 0 18px" }}>Read these again from HubSpot: {p.content.object_types.map((t) => t.replace(/_/g, " ")).join(", ")}. Activity that is already stored is not counted twice.</p>;
  }
}

function TextArea({ label, value, rows, onChange, hint }: { label: string; value: string; rows: number; onChange: (value: string) => void; hint?: string }) {
  return (
    <label style={{ ...text, fontSize: 13, display: "block" }}>
      <span style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>{label}</span>
      <textarea rows={rows} value={value} onChange={(e) => onChange(e.target.value)} style={area} />
      {hint && <span style={{ color: "var(--mid)", fontSize: 13 }}>{hint}</span>}
    </label>
  );
}

const linesOf = (value: string) => value.split("\n").map((l) => l.trim()).filter(Boolean);

/** Edits only text. Who or what the proposal is about cannot change, and kit points keep their source. */
function Editor({ proposal: p, onSave, onCancel }: { proposal: Proposal; onSave: (changes: Record<string, unknown>) => void; onCancel: () => void }) {
  const [subject, setSubject] = useState(p.kind === "MESSAGE_DRAFT" ? p.content.subject : p.kind === "CRM_TASK" ? p.content.title : "");
  const [body, setBody] = useState(p.kind === "MESSAGE_DRAFT" ? p.content.body : p.kind === "CRM_TASK" ? p.content.items.join("\n") : "");
  const [kit, setKit] = useState<KitPiece[]>(p.kind === "CONTENT_KIT" ? [{ role: "", points: p.content.summary }, ...p.content.pieces] : []);

  function save() {
    if (p.kind === "MESSAGE_DRAFT") onSave({ subject, body });
    else if (p.kind === "CRM_TASK") onSave({ title: subject, items: linesOf(body) });
    else {
      // An empty point is removed, and so is a part without points
      const parts = kit.map((part) => ({ ...part, points: part.points.filter((c) => c.text.trim()) }));
      onSave({ summary: parts[0].points, pieces: parts.slice(1).filter((part) => part.points.length > 0) });
    }
  }

  const change = (part: number, point: number, value: string) =>
    setKit(kit.map((k, i) => (i === part ? { ...k, points: k.points.map((c, j) => (j === point ? { ...c, text: value } : c)) } : k)));

  return (
    <div style={{ display: "grid", gap: 14, marginBottom: 18 }}>
      {p.kind === "CONTENT_KIT" ? (
        kit.map((part, i) => (
          <div key={part.role} style={{ display: "grid", gap: 8 }}>
            {part.points.map((claim, j) => (
              <TextArea key={j} rows={2} label={`${part.role ? `For ${part.role}` : "Summary"}, point ${j + 1}`} value={claim.text} onChange={(v) => change(i, j, v)} />
            ))}
          </div>
        ))
      ) : (
        <>
          <Field label={p.kind === "CRM_TASK" ? "Title" : "Subject"} value={subject} onChange={(e) => setSubject(e.target.value)} />
          <TextArea rows={p.kind === "CRM_TASK" ? 6 : 10} label="Text" value={body} onChange={setBody} hint={p.kind === "CRM_TASK" ? "One question per line" : undefined} />
        </>
      )}
      <div style={{ display: "flex", gap: 10 }}>
        <Button onClick={save}>Save the text</Button>
        <Button variant="secondary" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

export function ProposalCard({ proposal: p, onChange }: { proposal: Proposal; onChange: () => void }) {
  const { token, isDemo, role } = useSession();
  const [mode, setMode] = useState<"read" | "edit" | "reject">("read");
  const [isBusy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const scope = `p${p.id}`;
  const canDecide = allows(role, NEEDS[p.kind] ?? "seller");
  const copy = plainText(p);

  async function act(work: () => Promise<unknown>) {
    setProblem(null);
    setBusy(true);
    try {
      await work();
      setMode("read");
    } catch (e) {
      setProblem(errorText(e));
    } finally {
      setBusy(false);
      // Also after an error: someone else may have changed or decided it
      onChange();
    }
  }

  return (
    <Card>
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", marginBottom: 16 }}>
        <Badge tone="info">{KINDS[p.kind]}</Badge>
        {p.account_domain && <Link style={text} href={`/accounts/${encodeURIComponent(p.account_domain)}`}>{p.account_domain}</Link>}
        <span style={small}>
          {p.state === "waiting_approval" ? `Expires ${day(p.expires_at)}` : `Approved by ${p.decided_by}`}
          {p.edited_by && ` · Edited by ${p.edited_by}`}
        </span>
      </div>

      {mode === "edit" ? (
        <Editor proposal={p} onCancel={() => setMode("read")} onSave={(changes) => void act(() => editProposal(p.id, p.content_hash, changes, token))} />
      ) : (
        <ProposalText proposal={p} scope={scope} />
      )}
      <EvidenceList evidence={p.evidence} scope={scope} />

      {p.state === "approved" && p.kind === "CRM_TASK" && <div role="status" style={small}>The task is being created.</div>}
      {p.state === "approved" && p.kind === "MESSAGE_DRAFT" && (
        <div style={{ display: "grid", gap: 12 }}>
          {p.result.warning && <Notice tone="warning" title="This contact is over a limit">{p.result.warning}</Notice>}
          {p.is_mine ? (
            <>
              <Notice tone="success" title={p.result.send_before ? `Send it before ${time(p.result.send_before)}` : "Ready to send"}>
                harmoni does not send it. Copy it to your email program, and add the first name.
              </Notice>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                {copy && <Button onClick={() => void navigator.clipboard.writeText(copy)}>Copy</Button>}
                <Button variant="secondary" disabled={isDemo || isBusy} onClick={() => void act(() => closeMessage(p.id, true, token))}>I sent it</Button>
                <Button variant="secondary" disabled={isDemo || isBusy} onClick={() => void act(() => closeMessage(p.id, false, token))}>I did not send it</Button>
              </div>
            </>
          ) : (
            <div style={small}>{p.decided_by} is sending it.</div>
          )}
        </div>
      )}

      {p.state === "waiting_approval" && canDecide && mode !== "edit" && (
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
          <Button disabled={isDemo || isBusy} onClick={() => void act(() => approveProposal(p.id, p.content_hash, token))}>{approveLabel(p)}</Button>
          {p.editable.length > 0 && <Button variant="secondary" disabled={isDemo || isBusy} onClick={() => setMode("edit")}>Edit</Button>}
          <Button variant="danger" disabled={isDemo || isBusy} aria-expanded={mode === "reject"} onClick={() => setMode(mode === "reject" ? "read" : "reject")}>Reject</Button>
          {mode === "reject" && (
            <Select
              label="Why?"
              value=""
              onChange={(e) => void act(() => rejectProposal(p.id, p.content_hash, e.target.value as RejectionReason, token))}
              options={[{ value: "", label: "Choose a reason" }, ...Object.entries(REASONS).map(([value, label]) => ({ value, label }))]}
            />
          )}
          {isDemo && <span style={small}>Approvals do nothing in the demo.</span>}
        </div>
      )}
      {problem && <div style={{ marginTop: 14 }}><Notice tone="error" title="That did not work">{problem}</Notice></div>}
    </Card>
  );
}
