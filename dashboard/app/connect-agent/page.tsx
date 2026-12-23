"use client";

// Where an agent sends its user for approval. BRAND.md: "Messages, Agents and Comparison".

import type { Route } from "next";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Choices, CHANNELS } from "@/components/SenderPanel";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, Field, Notice, Page, errorText } from "@/components/ui";
import { answerAgentRequest, fetchAgentRequest } from "@/lib/api/messages";
import { useLive, useSession } from "@/lib/hooks/useLive";
import type { AgentRequest } from "@/lib/types";

const SAMPLE: AgentRequest = { client_name: "Research agent", redirect_host: "localhost", permissions: ["Sample permission"] };

function Approval() {
  const request = useSearchParams().get("request") ?? "";
  const { token, isDemo } = useSession();
  const { data, error } = useLive(["agent-request", request], (t) => fetchAgentRequest(request, t), () => SAMPLE);
  const [channels, setChannels] = useState(["EMAIL"]);
  const [limit, setLimit] = useState<number | null>(50);
  const [problem, setProblem] = useState<string | null>(null);
  const [isBusy, setBusy] = useState(false);

  if (!token && !isDemo) {
    const next = `/connect-agent?request=${encodeURIComponent(request)}`;
    return (
      <Notice tone="info" title="Sign in as an administrator to answer an agent's request">
        <Link href={`/login?next=${encodeURIComponent(next)}` as Route}>Sign in →</Link>
      </Notice>
    );
  }
  if (error) return <Notice tone="error" title="The request cannot be shown">{errorText(error)}</Notice>;
  if (!data) return <SkeletonCard />;

  async function answer(approve: boolean) {
    setBusy(true);
    setProblem(null);
    try {
      const body = approve ? { request, approve, channels, daily_limit: limit } : { request, approve };
      window.location.assign((await answerAgentRequest(body, token)).redirect_url);
    } catch (e) {
      setProblem(errorText(e));
      setBusy(false);
    }
  }

  return (
    <Card>
      <div style={{ display: "grid", gap: 18, fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 }}>
        <div>
          <strong style={{ fontWeight: 600 }}>“{data.client_name}”</strong> asks for access to this workspace. This name comes from the agent and is not verified.
          The answer is sent to <strong style={{ fontWeight: 600 }}>{data.redirect_host}</strong>. Continue only if you started this from your agent.
        </div>
        <div>
          It will be able to:
          <ul style={{ margin: "6px 0 0", paddingLeft: 20 }}>{data.permissions.map((p) => <li key={p}>{p}</li>)}</ul>
        </div>
        <Choices legend="Channels it may use" options={CHANNELS} chosen={channels} onChange={setChannels} />
        <div style={{ maxWidth: 240 }}>
          <Field label="Contacts per day (optional)" type="number" min={1} value={limit ?? ""} onChange={(e) => setLimit(e.target.value ? e.target.valueAsNumber : null)} />
        </div>
        <div style={{ color: "var(--mid)" }}>Every request is recorded. You can revoke the agent on the Governor page.</div>
        {problem && <Notice tone="error" title="The answer was not sent">{problem}</Notice>}
        <div style={{ display: "flex", gap: 8 }}>
          <Button disabled={isBusy || isDemo || channels.length === 0} onClick={() => void answer(true)}>Allow</Button>
          <Button variant="secondary" disabled={isBusy || isDemo} onClick={() => void answer(false)}>Refuse</Button>
        </div>
      </div>
    </Card>
  );
}

export default function ConnectAgentPage() {
  return (
    <Page nav="Agents" title="Connect an" accent="agent">
      <Suspense>
        <Approval />
      </Suspense>
    </Page>
  );
}
