// BRAND.md: "Recovery and Score Certainty" — score cards.

import { Badge } from "@/components/ui";
import type { MissingEvidence, ScoreEvidence } from "@/lib/types";

const MISSING: Record<MissingEvidence, string> = {
  NO_RECENT_SIGNALS: "no signals in 30 days",
  FEW_SIGNALS: "few signals",
  FEW_ACTIVE_PEOPLE: "only one person active, or nobody",
  ROLES_UNKNOWN: "roles of the committee unknown",
};

type Format = (value: number) => string;

export function ScoreValue({ value, evidence, format }: { value: number; evidence?: ScoreEvidence | null; format: Format }) {
  if (evidence?.status === "insufficient") return <>{`${format(evidence.low)}–${format(evidence.high)}`}</>;
  return <>{format(value)}</>;
}

export function ScoreNote({ score, format, children }: {
  score: { evidence?: ScoreEvidence | null; trained_on?: string | null };
  format: Format;
  children?: React.ReactNode;
}) {
  const { evidence } = score;
  return (
    <div style={{ display: "grid", gap: 4, justifyItems: "start" }}>
      {children}
      {evidence?.status === "insufficient" && (
        <>
          <Badge tone="warning">Not enough evidence</Badge>
          <div>Missing: {evidence.missing.map((code) => MISSING[code] ?? code).join("; ")}</div>
        </>
      )}
      {evidence && evidence.status !== "insufficient" && (
        <div>
          {`Likely ${format(evidence.low)} to ${format(evidence.high)}`}
          {evidence.status === "borderline" && ". Close to a limit"}
        </div>
      )}
      {score.trained_on === "SYNTHETIC" && <div>Model trained on synthetic data</div>}
    </div>
  );
}
