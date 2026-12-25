import { Badge, type Tone } from "@/components/ui";
import type { FatigueSeverity } from "@/lib/types";

const SEVERITY: Record<FatigueSeverity, { tone: Tone; label: string }> = {
  CRITICAL: { tone: "error", label: "Critical" },
  HIGH: { tone: "warning", label: "High" },
  MEDIUM: { tone: "neutral", label: "Medium" },
  LOW: { tone: "success", label: "Low" },
};

interface FatigueScoreBadgeProps {
  score: number;
  severity: FatigueSeverity;
  showScore?: boolean;
}

export function FatigueScoreBadge({
  score,
  severity,
  showScore = true,
}: FatigueScoreBadgeProps) {
  const { tone, label } = SEVERITY[severity];
  return (
    <Badge tone={tone}>
      {label}
      {showScore && <span>{Math.round(score)}</span>}
    </Badge>
  );
}
