"use client";

// BRAND.md: "Setup, Committee Map and Access Review".

import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Card, LoadError, Section, type Tone } from "@/components/ui";
import { fetchCommitteeMap } from "@/lib/api/accounts";
import { demoCommitteeMap } from "@/lib/demo/settings";
import { useLive } from "@/lib/hooks/useLive";
import type { CommitteePerson } from "@/lib/types";

const STATES: Record<CommitteePerson["state"], { tone: Tone; label: string }> = {
  REACHED: { tone: "success", label: "replied recently" },
  SILENT: { tone: "warning", label: "contacted, no reply" },
  NOT_CONTACTED: { tone: "neutral", label: "not contacted" },
  UNREACHABLE: { tone: "error", label: "address does not work" },
};

export function CommitteeMap({ domain }: { domain: string }) {
  const { data, error, refetch } = useLive(["committee-map", domain], (t) => fetchCommitteeMap(domain, t), demoCommitteeMap);
  return (
    <Section
      eyebrow="Buying committee"
      title="Who we"
      accent="know"
      description={`People by department and role, and whether they replied in the last ${data?.days ?? 60} days. Finance, technology, procurement and legal usually take part in a purchase.`}
    >
      {error ? (
        <LoadError what="The committee map" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <Card>
          <dl style={{ margin: 0, display: "grid", gridTemplateColumns: "minmax(110px, 160px) 1fr", gap: "14px 20px", alignItems: "baseline", fontFamily: "var(--fb)", fontSize: 13 }}>
            {data.departments.map(({ department, people }) => (
              <div key={department ?? "other"} style={{ display: "contents" }}>
                <dt style={{ fontWeight: 600, textTransform: "capitalize" }}>{department ?? "Department unknown"}</dt>
                <dd style={{ margin: 0, display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {people.length === 0 && <span style={{ color: "var(--mid)" }}>Nobody known yet</span>}
                  {people.map((person, i) => (
                    <Badge key={i} tone={STATES[person.state].tone}>{`${person.role}: ${STATES[person.state].label}`}</Badge>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
        </Card>
      )}
    </Section>
  );
}
