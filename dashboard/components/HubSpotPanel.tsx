"use client";

// BRAND.md: "Data States and Evidence". Connection state and import progress.

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, LoadError, Notice, Table, errorText, type Tone } from "@/components/ui";
import { disconnect, fetchAuthorizeUrl, fetchConnection } from "@/lib/api/settings";
import { demoConnection } from "@/lib/demo/settings";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { CrmConnection } from "@/lib/types";

const STATUS: Record<CrmConnection["status"], { tone: Tone; label: string }> = {
  NOT_CONNECTED: { tone: "neutral", label: "Not connected" },
  ACTIVE: { tone: "success", label: "Connected" },
  NEEDS_RECONNECT: { tone: "error", label: "Reconnect needed" },
  DISCONNECTED: { tone: "neutral", label: "Disconnected" },
};
const PROGRESS_TONE: Record<string, Tone> = { DONE: "success", RUNNING: "warning", FAILED: "error" };

export function HubSpotPanel() {
  const { token, isDemo, role } = useSession();
  const canEdit = allows(role, "admin");
  const { data, error, refetch } = useLive(["hubspot"], fetchConnection, demoConnection, 15_000);
  const [problem, setProblem] = useState<string | null>(null);
  const [isBusy, setBusy] = useState(false);

  if (error) return <LoadError what="The HubSpot connection" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  const isActive = data.status === "ACTIVE";

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setProblem(null);
    try {
      await action();
    } catch (e) {
      setProblem(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <div style={{ display: "flex", alignItems: "center", gap: 16, flexWrap: "wrap", marginBottom: 16, fontFamily: "var(--fb)", fontSize: 13 }}>
        <strong style={{ fontWeight: 600 }}>HubSpot</strong>
        <Badge tone={STATUS[data.status].tone}>{STATUS[data.status].label}</Badge>
        <span style={{ color: "var(--mid)", flex: 1 }}>
          {data.last_synced_at ? `Last sync ${new Date(data.last_synced_at).toLocaleString()}` : "Reads contact, deal and activity records. Never message content."}
        </span>
        {!canEdit ? null : isActive ? (
          <Button variant="danger" disabled={isBusy || isDemo} onClick={() => void run(async () => { await disconnect(token); refetch(); })}>
            Disconnect
          </Button>
        ) : (
          <Button disabled={isBusy || isDemo} onClick={() => void run(async () => { window.location.assign((await fetchAuthorizeUrl(token)).authorize_url); })}>
            {data.status === "NOT_CONNECTED" ? "Connect HubSpot" : "Reconnect"}
          </Button>
        )}
      </div>
      {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
      {isActive && data.last_sync_error && <Notice tone="warning" title="The last sync did not finish">{data.last_sync_error}</Notice>}
      {isActive && data.progress.length === 0 && <Notice tone="info" title="The import starts in a moment">It reads the last 90 days.</Notice>}
      {data.progress.length > 0 && (
        <Table
          label="Import progress"
          head={["Records", "Read", "Status"]}
          rows={data.progress.map((p) => ({
            key: p.object_type,
            cells: [
              p.object_type.replace(/_/g, " "),
              p.records.toLocaleString(),
              <span key="s">
                <Badge tone={PROGRESS_TONE[p.status]}>{p.status.toLowerCase()}</Badge> {p.error}
              </span>,
            ],
          }))}
        />
      )}
    </Card>
  );
}
