"use client";

// BRAND.md: "Account Brief and Agent Settings".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, Field, LoadError, Notice, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fetchAgentSettings, saveAgentSettings } from "@/lib/api/agents";
import { demoAgentSettings } from "@/lib/demo/agents";
import { useLive, useSession } from "@/lib/hooks/useLive";
import type { AgentSettings } from "@/lib/types";

const text: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 };
const usd = (value: number) => `$${value.toFixed(2)}`;

function Form({ saved, onSaved }: { saved: AgentSettings; onSaved: () => void }) {
  const { token, isDemo } = useSession();
  const [isEnabled, setEnabled] = useState(saved.is_enabled);
  const [budget, setBudget] = useState(String(saved.monthly_budget_usd));
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    try {
      await saveAgentSettings({ is_enabled: isEnabled, monthly_budget_usd: Number(budget) }, token);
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
          <strong style={{ fontWeight: 600 }}>Allow account briefs</strong>
          <br />
          <span style={{ color: "var(--mid)", fontSize: 12 }}>
            Scores, deal amounts and dates, contact dates and general roles go to the model provider. Names, email addresses, the
            company&apos;s name and message text do not. Turning this off also stops waiting requests.
          </span>
        </span>
      </label>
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
          hint="No new brief starts a model call that could go over it."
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

export function AgentPanel() {
  const { data, error, refetch } = useLive(["agent-settings"], fetchAgentSettings, demoAgentSettings);
  if (error instanceof ApiError && error.status === 503)
    return <Notice tone="info" title="Agent workflows are not enabled for this installation" />;
  if (error) return <LoadError what="The agent settings" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;
  return (
    <Card>
      <Form saved={data} onSaved={refetch} />
    </Card>
  );
}
