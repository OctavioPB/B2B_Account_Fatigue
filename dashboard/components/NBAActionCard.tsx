"use client";

import { Badge, Button, type Tone } from "@/components/ui";
import type { NextBestAction, NBAActionType } from "@/lib/types";

type Urgency = "low" | "medium" | "high" | "critical";

/** One name for each action, in every view: what a person decides. */
export const ACTION_META: Record<NBAActionType, { label: string; description: string; urgency: Urgency }> = {
  COOLDOWN: { label: "Pause outreach", description: "Pause all outreach, because account fatigue is high.", urgency: "critical" },
  DEAL_REVIEW: { label: "Review the deal", description: "Review internally, because the churn risk is high.", urgency: "high" },
  EXEC_ESCALATION: { label: "Involve an executive", description: "Ask an executive to make the next contact.", urgency: "high" },
  PRICING_TRIGGER: { label: "Share pricing", description: "Show pricing and return on investment now.", urgency: "medium" },
  ACCELERATE: { label: "Speed up contact", description: "Intent is high, so contact can be more frequent.", urgency: "medium" },
  RE_ENGAGE: { label: "Contact them again", description: "Start a personal sequence to restart the conversation.", urgency: "medium" },
  NURTURE: { label: "Keep in touch", description: "Share useful content without pressure.", urgency: "low" },
};

const URGENCY_TONE: Record<Urgency, Tone> = { critical: "error", high: "warning", medium: "info", low: "success" };

const whole = (score: number | null) => (score === null ? "—" : String(Math.round(score)));

interface NBAActionCardProps {
  action: NextBestAction;
  onDispatch?: (action: NextBestAction) => void;
}

export function NBAActionCard({ action, onDispatch }: NBAActionCardProps) {
  const meta = ACTION_META[action.action_type];
  const scores = [
    { label: "Fatigue", value: whole(action.fatigue_score) },
    { label: "Intent", value: whole(action.intent_score) },
    { label: "Churn", value: action.churn_probability === null ? "—" : `${Math.round(action.churn_probability * 100)}%` },
  ];

  return (
    <div className="ui-card">
      <div style={{ display: "flex", justifyContent: "space-between", gap: 12, alignItems: "center" }}>
        <strong style={{ fontSize: 18 }}>{meta.label}</strong>
        <Badge tone={URGENCY_TONE[meta.urgency]}>Priority <span>{action.priority}</span></Badge>
      </div>
      <p style={{ margin: "4px 0 14px", color: "var(--mid)" }}>{meta.description}</p>
      <p style={{ margin: "0 0 16px" }}>{action.rationale}</p>
      <dl style={{ display: "flex", flexWrap: "wrap", gap: "12px 32px", margin: 0 }}>
        {scores.map(({ label, value }) => (
          <div key={label}>
            <dt style={{ fontSize: 13, color: "var(--mid)" }}>{label}</dt>
            <dd style={{ margin: 0, fontSize: 20, fontWeight: 700 }}>{value}</dd>
          </div>
        ))}
      </dl>
      {onDispatch && <div style={{ marginTop: 16 }}><Button onClick={() => onDispatch(action)}>Dispatch action →</Button></div>}
    </div>
  );
}
