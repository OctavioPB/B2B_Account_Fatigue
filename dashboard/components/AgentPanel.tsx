"use client";

// BRAND.md: "Account Brief and Agent Settings".

import { useState } from "react";
import { EvidenceList, RunView, list, useRun } from "@/components/AgentParts";
import { SkeletonCard } from "@/components/SkeletonCard";
import { KINDS } from "@/components/ProposalCard";
import { Button, Card, Field, LoadError, Notice, Select, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchAgentSettings, fetchDataCheck, requestDataCheck, saveAgentSettings } from "@/lib/api/agents";
import { demoAgentSettings, demoDataCheck } from "@/lib/demo/agents";
import { useLive, useSession } from "@/lib/hooks/useLive";
import type { AgentSettings, ProposalKind } from "@/lib/types";

const LEVELS = ["Off", "People approve each one", "Create without asking"];
const ABOUT: Record<ProposalKind, string> = {
  CRM_TASK: "An agenda for the owner of a deal. It is internal and can be deleted.",
  COMMITTEE_UPDATE: "Marks people whose address no longer works.",
  MESSAGE_DRAFT: "A person approves and sends every email.",
  CONTENT_KIT: "Uses only your approved content.",
  DATA_FIX: "Reads failed imports again. Only admins approve this.",
  PLAYBOOK_CHANGE: "Once a month, at most one new value for a setting. It is computed from rejected recommendations, without a model.",
};
const FINDINGS: Record<string, string> = {
  IMPORT_FAILED: "An import failed",
  NO_PERMISSION: "HubSpot does not allow reading marketing emails",
  STOPPED: "Signals stopped",
  DROPPED: "Signals dropped",
  UNASSIGNED: "Many signals have no company",
};
const FIXES: Record<string, string> = {
  IMPORT_AGAIN: "Approve the new import in Approvals.",
  RECONNECT: "Connect HubSpot again and allow marketing emails.",
  CHECK_INGESTION: "All sources changed together, so check the ingestion service first.",
  CHECK_SOURCE: "Check that this source still sends events.",
  REVIEW_ALIASES: "Review the domains that belong to your accounts.",
};

const text: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 };
const usd = (value: number) => `$${value.toFixed(2)}`;

function Form({ saved, onSaved }: { saved: AgentSettings; onSaved: () => void }) {
  const { token, isDemo } = useSession();
  const [isEnabled, setEnabled] = useState(saved.is_enabled);
  const [budget, setBudget] = useState(String(saved.monthly_budget_usd));
  const [levels, setLevels] = useState(saved.levels);
  const [isAutomatic, setAutomatic] = useState(saved.auto_deal_review);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    try {
      await saveAgentSettings({ is_enabled: isEnabled, monthly_budget_usd: Number(budget), levels, auto_deal_review: isAutomatic }, token);
      setResult({ ok: true, text: "Saved" });
      onSaved();
    } catch (error) {
      setResult({ ok: false, text: errorText(error) });
    }
  }

  return (
    <form onSubmit={(e) => void save(e)} style={{ ...text, display: "grid", gap: 18 }}>
      <label style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
        <input type="checkbox" checked={isEnabled} onChange={(e) => setEnabled(e.target.checked)} />
        <span>
          <strong style={{ fontWeight: 600 }}>Allow agents</strong>
          <br />
          <span style={{ color: "var(--mid)", fontSize: 12 }}>
            Scores, deal amounts and dates, contact dates and general roles go to the model provider. Names, email addresses, the
            company&apos;s name and message text do not. Turning this off also stops waiting requests.
          </span>
        </span>
      </label>
      <label style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
        <input type="checkbox" checked={isAutomatic} onChange={(e) => setAutomatic(e.target.checked)} />
        <span>
          <strong style={{ fontWeight: 600 }}>Prepare a deal review for every recommendation to hold one</strong>
          <br />
          <span style={{ color: "var(--mid)", fontSize: 12 }}>Once per recommendation, within the budget.</span>
        </span>
      </label>
      <div style={{ display: "grid", gap: 12 }}>
        <strong style={{ fontWeight: 600 }}>What agents can propose</strong>
        {(Object.keys(ABOUT) as ProposalKind[]).map((kind) => (
          <div key={kind} style={{ display: "flex", gap: 14, alignItems: "center", flexWrap: "wrap" }}>
            <Select
              label={KINDS[kind]}
              value={String(levels[kind])}
              onChange={(e) => setLevels({ ...levels, [kind]: Number(e.target.value) })}
              options={LEVELS.slice(0, saved.max_levels[kind] + 1).map((label, value) => ({ value: String(value), label }))}
            />
            <span>
              {KINDS[kind]}. <span style={{ color: "var(--mid)", fontSize: 12 }}>{ABOUT[kind]}</span>
            </span>
          </div>
        ))}
      </div>
      <div style={{ maxWidth: 220 }}>
        <Field
          label="Monthly budget (US dollars)"
          type="number"
          min={0}
          max={10000}
          step="0.01"
          required
          value={budget}
          onChange={(e) => setBudget(e.target.value)}
          hint="No model call starts that could go over it."
        />
      </div>
      <div style={{ fontSize: 12, color: "var(--mid)" }}>
        {`This month: ${usd(saved.spent_usd)} used, ${saved.completed} briefs`}
        {saved.average_cost_usd !== null && `, ${usd(saved.average_cost_usd)} on average`}
      </div>
      {result && <Notice tone={result.ok ? "success" : "error"} title={result.ok ? result.text : "The settings were not saved"}>{result.ok ? null : result.text}</Notice>}
      <div>
        <Button type="submit" disabled={isDemo}>Save agent settings</Button>
      </div>
    </form>
  );
}

function DataSources() {
  const run = useRun(["data-check"], fetchDataCheck, demoDataCheck, requestDataCheck);
  const output = run.data?.output;
  return (
    <RunView run={run} what="data check" verb={["Start", "done"]} needs="admin" hasResult={Boolean(output)} intro="It looks for failed imports and sudden drops in signals, and also runs once a day.">
      {output && (
        <Card>
          {output.findings.length === 0 ? (
            <Notice tone="success" title="No problem was found in the data sources" />
          ) : (
            <>
              <ul style={list}>
                {output.findings.map((f) => (
                  <li key={f.code + f.source}>
                    <strong style={{ fontWeight: 600 }}>{FINDINGS[f.code] ?? f.code}</strong>
                    {f.source !== "all" && ` (${f.source})`}. {FIXES[f.fix] ?? ""}
                  </li>
                ))}
              </ul>
              <EvidenceList evidence={run.data?.evidence ?? []} scope="data" />
            </>
          )}
        </Card>
      )}
    </RunView>
  );
}

export function AgentPanel() {
  const { data, error, refetch } = useLive(["agent-settings"], fetchAgentSettings, demoAgentSettings);
  if (error instanceof ApiError && error.status === 503)
    return <Notice tone="info" title="Agent workflows are not enabled for this installation" />;
  if (error) return <LoadError what="The agent settings" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  return (
    <div style={{ display: "grid", gap: 20 }}>
      <Card>
        <Form saved={data} onSaved={refetch} />
      </Card>
      {data.is_enabled && <DataSources />}
    </div>
  );
}
