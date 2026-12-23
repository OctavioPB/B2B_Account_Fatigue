// BRAND.md: "Data States and Evidence" — evidence line under scores.

import { Badge } from "@/components/ui";
import { useNow } from "@/lib/hooks/useNow";
import type { SignalCoverage } from "@/lib/types";

const STALE_MS = 24 * 3_600_000;

interface EvidenceLineProps {
  dataAsOf: string | null;
  coverage: SignalCoverage;
}

export function EvidenceLine({ dataAsOf, coverage }: EvidenceLineProps) {
  const now = useNow();
  const connected = coverage.sources_connected.length;
  const total = connected + coverage.sources_missing.length;
  const isStale = !dataAsOf || now - new Date(dataAsOf).getTime() > STALE_MS;
  const parts = [
    dataAsOf ? `Data as of ${new Date(dataAsOf).toLocaleString()}` : "No events received yet",
    `${connected} of ${total} sources connected`,
    `${coverage.members_with_activity} of ${coverage.members_known} people active`,
  ];
  return (
    <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", fontFamily: "var(--fb)", fontSize: 12, color: "var(--mid)", margin: "0 0 32px" }}>
      <span>{parts.join(" · ")}</span>
      {(isStale || connected <= 1) && (
        <Badge tone="warning">{isStale ? "No events in 24 hours" : "Limited evidence"}</Badge>
      )}
      {coverage.sources_missing.length > 0 && <span>Missing: {coverage.sources_missing.join(", ")}</span>}
    </div>
  );
}
