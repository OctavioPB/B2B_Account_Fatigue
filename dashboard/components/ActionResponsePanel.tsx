"use client";

import { useEffect, useState } from "react";
import { ACTION_META } from "@/components/NBAActionCard";
import { Button, Notice, Select, errorText } from "@/components/ui";
import { recordActionEvent } from "@/lib/api/accounts";
import { useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { ActionEvent, ActionResponse, NBAActionType, NextBestAction, RejectionReason, ResponseType } from "@/lib/types";

export const REASONS: Record<RejectionReason, string> = {
  WRONG_TIMING: "Wrong timing",
  ALREADY_DONE: "Already done",
  MISSING_CONTEXT: "Context is missing",
  WRONG_DATA: "The data is wrong",
  DISAGREE: "I disagree",
};
const DONE: Record<ResponseType, string> = {
  ACCEPTED: "Accepted",
  CHANGED: "Changed",
  REJECTED: "Rejected",
  EXECUTED: "Done",
};
const PROTECTED: NBAActionType[] = ["COOLDOWN", "DEAL_REVIEW"];

function describe(response: ActionResponse): string {
  const detail = response.reason
    ? `: ${REASONS[response.reason]}`
    : response.changed_to
      ? ` to ${ACTION_META[response.changed_to].label}`
      : "";
  const day = new Date(response.created_at).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  return `${DONE[response.event_type]}${detail}, by ${response.actor}, ${day}`;
}

export function ActionResponsePanel({ action, onChange }: { action: NextBestAction; onChange: (response: ActionResponse) => void }) {
  const { token, isDemo, role } = useSession();
  const [open, setOpen] = useState<"CHANGED" | "REJECTED" | null>(null);
  const [choice, setChoice] = useState("");
  const [given, setGiven] = useState<ActionResponse | null>(null);
  const [isReopened, setReopened] = useState(false);
  const [isSending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const response = given ?? action.response;

  useEffect(() => {
    // Shown is recorded once per action by the API. A failure must not disturb the reader
    if (!isDemo && token) recordActionEvent(action.id, { event_type: "SHOWN" }, token).catch(() => undefined);
  }, [action.id, isDemo, token]);

  async function respond(event: ActionEvent & { event_type: ResponseType }) {
    setProblem(null);
    setSending(true);
    try {
      const answer = { reason: null, changed_to: null, ...event, actor: "you", created_at: new Date().toISOString() };
      if (!isDemo) await recordActionEvent(action.id, event, token);
      setGiven(answer);
      setReopened(false);
      onChange(answer);
      setOpen(null);
      setChoice("");
    } catch (e) {
      setProblem(errorText(e));
    } finally {
      setSending(false);
    }
  }

  function start(kind: "CHANGED" | "REJECTED") {
    setChoice("");
    setOpen(open === kind ? null : kind);
  }

  return (
    <div style={{ display: "grid", gap: 14, marginTop: 16 }}>
      {response && <div role="status" style={{ fontWeight: 600 }}>{describe(response)}</div>}
      {response?.event_type === "REJECTED" && action.action_type === "COOLDOWN" && <div>The pause continues until its end date.</div>}
      {allows(role, "seller") &&
        (response && !isReopened ? (
          <div><Button variant="secondary" onClick={() => setReopened(true)}>Change the answer</Button></div>
        ) : (
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <Button disabled={isSending} onClick={() => void respond({ event_type: "ACCEPTED" })}>Accept</Button>
            {!PROTECTED.includes(action.action_type) && (
              <Button variant="secondary" aria-expanded={open === "CHANGED"} onClick={() => start("CHANGED")}>Change</Button>
            )}
            <Button variant="secondary" aria-expanded={open === "REJECTED"} onClick={() => start("REJECTED")}>Reject</Button>
          </div>
        ))}
      {open === "REJECTED" && (
        <div role="group" aria-label="Why do you reject it?">
          <div style={{ marginBottom: 8, fontWeight: 600 }}>Why do you reject it?</div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {Object.entries(REASONS).map(([reason, label]) => (
              <Button key={reason} variant="secondary" disabled={isSending} onClick={() => void respond({ event_type: "REJECTED", reason: reason as RejectionReason })}>
                {label}
              </Button>
            ))}
          </div>
        </div>
      )}
      {open === "CHANGED" && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <Select
            label="New action"
            value={choice}
            onChange={(e) => setChoice(e.target.value)}
            options={[
              { value: "", label: "Choose an action" },
              ...(Object.keys(ACTION_META) as NBAActionType[])
                .filter((type) => type !== action.action_type)
                .map((value) => ({ value, label: ACTION_META[value].label })),
            ]}
          />
          <Button disabled={!choice || isSending} onClick={() => void respond({ event_type: "CHANGED", changed_to: choice as NBAActionType })}>Confirm</Button>
        </div>
      )}
      {problem && <Notice tone="error" title="The response was not saved">{problem}</Notice>}
    </div>
  );
}
