"use client";

// BRAND.md: "Setup, Committee Map and Access Review".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, LoadError, Notice, errorText } from "@/components/ui";
import { confirmAccess, fetchAccessReview } from "@/lib/api/users";
import { demoAccessReview } from "@/lib/demo/settings";
import { useLive, useSession } from "@/lib/hooks/useLive";

const FINDINGS = { UNUSED: "did not sign in for 90 days", NEVER_SIGNED_IN: "never signed in" };
const date = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

export function AccessReviewPanel() {
  const { token, isDemo } = useSession();
  const { data, error, refetch } = useLive(["access-review"], fetchAccessReview, demoAccessReview);
  const [problem, setProblem] = useState<string | null>(null);
  if (error) return <LoadError what="The access review" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  const flagged = data.people.filter((p) => p.findings.length > 0);

  async function confirm(people: typeof flagged) {
    setProblem(null);
    try {
      await confirmAccess(people, token);
    } catch (e) {
      setProblem(errorText(e));
    }
    refetch();
  }

  return (
    <Card>
      <div style={{ display: "grid", gap: 14, fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 }}>
        <strong style={{ fontWeight: 600 }}>Access review</strong>
        {data.is_due ? (
          <Notice tone="warning" title="The access should be checked now">Every 90 days, look at who has access and with which role. Each check is recorded.</Notice>
        ) : (
          <div>Last checked on {date(data.history[0].created_at)}. The next check is due 90 days later.</div>
        )}
        {flagged.length > 0 && (
          <ul style={{ margin: 0, paddingLeft: 20 }}>
            {flagged.map((p) => (
              <li key={p.id}>{p.name} ({p.role}) {p.findings.map((f) => FINDINGS[f]).join(", ")}</li>
            ))}
          </ul>
        )}
        {problem && <Notice tone="error" title="The review was not saved">{problem}</Notice>}
        <div>
          <Button variant={data.is_due ? "primary" : "secondary"} disabled={isDemo} onClick={() => void confirm(data.people)}>
            Confirm that this access is right
          </Button>
        </div>
        {data.history.length > 0 && (
          <div style={{ fontSize: 12, color: "var(--mid)" }}>
            {data.history.map((r) => `${date(r.created_at)}, ${r.reviewed_by}, ${r.people} people`).join(" · ")}
          </div>
        )}
      </div>
    </Card>
  );
}
