import Link from "next/link";
import { FatigueScoreBadge } from "@/components/FatigueScoreBadge";
import { ACTION_META } from "@/components/NBAActionCard";
import { Badge, Meter, Table, Unknown, type Tone } from "@/components/ui";
import type { AccountListItem, ChurnRiskLevel } from "@/lib/types";

const RISK_TONE: Record<ChurnRiskLevel, Tone> = {
  LOW: "success",
  MEDIUM: "neutral",
  HIGH: "warning",
  CRITICAL: "error",
};

export function bandLabel(band: string | null): string {
  if (!band) return "—";
  const text = band.replace(/_/g, " ").toLowerCase();
  return band === "SMB" ? "SMB" : text.charAt(0).toUpperCase() + text.slice(1);
}

export function AccountTable({ items }: { items: AccountListItem[] }) {
  return (
    <Table
      label="Accounts"
      head={["Account", "Fatigue", "Intent", "Churn", "Next best action", "Size", "Committee"]}
      rows={items.map((a) => ({
        key: a.domain,
        cells: [
          <div key="name">
            <Link href={`/accounts/${encodeURIComponent(a.domain)}`} style={{ fontWeight: 600 }}>{a.display_name ?? a.domain}</Link>
            <div style={{ fontSize: 13, color: "var(--mid)" }}>{a.domain}</div>
          </div>,
          a.fatigue_score !== null && a.fatigue_severity ? (
            <FatigueScoreBadge key="f" score={a.fatigue_score} severity={a.fatigue_severity} />
          ) : (
            <Unknown key="f" />
          ),
          a.intent_score !== null ? (
            <div key="i" style={{ minWidth: 90 }}>{Math.round(a.intent_score)}<Meter value={a.intent_score} color="var(--intent)" /></div>
          ) : (
            <Unknown key="i" />
          ),
          a.churn_probability !== null && a.churn_risk_level ? (
            <Badge key="c" tone={RISK_TONE[a.churn_risk_level]}>{Math.round(a.churn_probability * 100)}%</Badge>
          ) : (
            <Unknown key="c" />
          ),
          a.action_type ? ACTION_META[a.action_type].label : "—",
          bandLabel(a.arr_band),
          `${a.committee_size} known`,
        ],
      }))}
    />
  );
}
