"use client";

// BRAND.md: "Account Brief and Agent Settings".

import { Claims, EvidenceList, Lines, RunFooter, RunView, useRun } from "@/components/AgentParts";
import { Card, Notice, Section } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchBrief, requestBrief } from "@/lib/api/agents";
import { demoBrief } from "@/lib/demo/agents";
import type { AccountBrief as Brief } from "@/lib/types";

function Content({ data }: { data: Brief }) {
  const { brief, evidence } = data;
  if (!brief) return null;
  return (
    <Card>
      {brief.status === "insufficient_evidence" && (
        <div style={{ marginBottom: 16 }}>
          <Notice tone="info" title="There is not enough evidence for a brief">More recorded activity is needed for this account.</Notice>
        </div>
      )}
      <Claims title="What changed" claims={brief.changes} scope="brief" />
      <Claims title="Why it matters" claims={brief.importance} scope="brief" />
      <Lines title="Open questions" lines={brief.questions} />
      <EvidenceList evidence={evidence} scope="brief" />
      <RunFooter run={data} />
    </Card>
  );
}

export function AccountBrief({ domain }: { domain: string }) {
  const run = useRun(["brief", domain], (t) => fetchBrief(domain, t), demoBrief, (t) => requestBrief(domain, t));
  const { data, error } = run;

  // The feature is off for this installation, or nobody in the workspace turned it on
  if (error instanceof ApiError && error.status === 503) return null;
  if (data && !data.is_enabled && !data.brief) return null;

  return (
    <Section eyebrow="Account brief" title="What changed and" accent="why it matters">
      <RunView run={run} what="brief" hasResult={Boolean(data?.brief)} intro="A brief summarizes the last 60 days, and every statement links to its evidence.">
        {data && <Content data={data} />}
      </RunView>
    </Section>
  );
}
