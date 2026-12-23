"use client";

// BRAND.md: "Recovery and Score Certainty".

import { useState } from "react";
import { RecoveryChart, shortDate } from "@/components/RecoveryChart";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, Field, LoadError, Notice, Section, Select, StatCard, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { askWhatIf } from "@/lib/api/accounts";
import { demoRecovery } from "@/lib/demo/recovery";
import { useRecovery } from "@/lib/hooks/useAccounts";
import { useSession } from "@/lib/hooks/useLive";
import type { PlannedContact, Recovery, RecoveryForecast } from "@/lib/types";

const DAY = 86_400_000;
const HORIZON = 45;

/** "now" if the date is not in the future. */
function when(forecast: RecoveryForecast): string {
  return new Date(forecast.ready_at).getTime() <= Date.now() + 60_000 ? "now" : `on ${shortDate(forecast.ready_at)}`;
}

function origin(data: Recovery): string {
  if (data.model_version === "built-in") return "Set by hand. Not learned from data yet";
  return data.is_learned ? "Learned from this account" : "Learned from similar accounts";
}

function WhatIf({ domain, onAnswer }: { domain: string; onAnswer: (answer: Recovery | null) => void }) {
  const { token, isDemo } = useSession();
  const [count, setCount] = useState("3");
  const [channel, setChannel] = useState<PlannedContact["channel"]>("EMAIL");
  const [first, setFirst] = useState("1");
  const [gap, setGap] = useState("2");
  const [answer, setAnswer] = useState<Recovery | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isTooLate = Number(first) + (Number(count) - 1) * Number(gap) > HORIZON;

  async function ask(e: React.FormEvent) {
    e.preventDefault();
    const contacts = Array.from({ length: Number(count) }, (_, i) => ({
      // A minute early, so that the last day is still inside the limit
      at: new Date(Date.now() + (Number(first) + i * Number(gap)) * DAY - 60_000).toISOString(),
      channel,
    }));
    try {
      const found = isDemo ? demoRecovery(domain, contacts) : await askWhatIf(domain, contacts, token);
      setAnswer(found);
      setError(null);
      onAnswer(found);
    } catch (failure) {
      setError(errorText(failure));
    }
  }

  const { with_plan: after, without_plan: before } = answer ?? {};
  return (
    <form onSubmit={(e) => void ask(e)} style={{ display: "grid", gap: 14, fontFamily: "var(--fb)", fontSize: 13 }}>
      <strong style={{ fontWeight: 600 }}>What if we contact them?</strong>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))", gap: 14, alignItems: "end" }}>
        <Field label="Contacts" type="number" min={1} max={20} required value={count} onChange={(e) => setCount(e.target.value)} />
        <div style={{ display: "grid", gap: 6, fontSize: 12 }}>
          <span aria-hidden style={{ fontWeight: 600 }}>Channel</span>
          <Select
            label="Channel"
            value={channel}
            onChange={(e) => setChannel(e.target.value as PlannedContact["channel"])}
            options={[{ value: "EMAIL", label: "Email" }, { value: "PHONE", label: "Phone" }, { value: "LINKEDIN", label: "LinkedIn" }]}
          />
        </div>
        <Field label="First one in (days)" type="number" min={0} max={HORIZON} required value={first} onChange={(e) => setFirst(e.target.value)} />
        <Field label="Days between" type="number" min={0} max={30} required value={gap} onChange={(e) => setGap(e.target.value)} />
      </div>
      {isTooLate && <div style={{ color: "var(--mid)" }}>{`The last contact must be within ${HORIZON} days.`}</div>}
      <div style={{ display: "flex", gap: 10 }}>
        <Button type="submit" disabled={isTooLate}>Calculate</Button>
        {answer && (
          <Button type="button" variant="secondary" onClick={() => { setAnswer(null); onAnswer(null); }}>Remove the plan</Button>
        )}
      </div>
      {error && <Notice tone="error" title="The plan was not calculated">{error}</Notice>}
      {answer && after && before && (
        <Notice tone="info" title={`Ready again ${when(after)}, instead of ${when(answer.current)}`}>
          {`After the last contact the load would be ${Math.round(after.level)}, and ${Math.round(before.level)} without these contacts. Nothing was saved or sent.`}
        </Notice>
      )}
    </form>
  );
}

export function RecoveryPanel({ domain }: { domain: string }) {
  const { data, error, refetch } = useRecovery(domain);
  const [plan, setPlan] = useState<Recovery | null>(null);
  if (error instanceof ApiError && error.status === 503) return null;

  const shown = plan ?? data;
  return (
    <Section
      eyebrow="Recovery"
      title="When to"
      accent="contact again"
      description={
        data?.sets_pauses
          ? "An estimate from past contacts and replies. It also sets the length of pauses, within fixed limits."
          : "An estimate from past contacts. It does not change pauses or recommendations."
      }
    >
      {error ? (
        <LoadError what="The estimate" error={error} onRetry={refetch} />
      ) : !data || !shown ? (
        <SkeletonCard />
      ) : (
        <div style={{ display: "grid", gap: 16 }}>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 16 }}>
            <StatCard
              label="Contact load"
              value={Math.round(data.current.level)}
              note={`Likely ${Math.round(data.current.level_low)} to ${Math.round(data.current.level_high)}. The usual rate gives 50`}
            />
            <StatCard
              label="Ready for contact"
              value={when(data.current) === "now" ? "Now" : shortDate(data.current.ready_at)}
              note={when(data.current) === "now" ? "The load is already low" : `Likely ${shortDate(data.current.ready_low)} to ${shortDate(data.current.ready_high)}`}
            />
            <StatCard label="Load halves in" value={`${Math.round(data.current.half_life_days)} days`} note={origin(data)} />
          </div>
          <Card>
            <div style={{ display: "grid", gap: 24 }}>
              <RecoveryChart
                curve={shown.curve}
                readyLevel={shown.ready_level}
                label={plan ? "Contact load with the planned contacts" : "Contact load if nobody contacts the account"}
              />
              <div style={{ fontFamily: "var(--fb)", fontSize: 12, color: "var(--mid)" }}>
                {plan ? "With the planned contacts." : "If nobody contacts the account from today."}
              </div>
              <WhatIf domain={domain} onAnswer={setPlan} />
            </div>
          </Card>
        </div>
      )}
    </Section>
  );
}
