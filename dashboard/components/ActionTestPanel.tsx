"use client";

// BRAND.md: "Priority and Tests".

import { useState } from "react";
import { ACTION_META } from "@/components/NBAActionCard";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, Select, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { endTest, fetchTest, startTest } from "@/lib/api/priority";
import { demoTest } from "@/lib/demo/priority";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { ActionTest, NBAActionType, NewActionTest } from "@/lib/types";

/** Only pairs that the rules accept in the same state. */
const PAIRS: [NBAActionType, NBAActionType][] = [
  ["RE_ENGAGE", "NURTURE"],
  ["NURTURE", "RE_ENGAGE"],
  ["PRICING_TRIGGER", "NURTURE"],
  ["ACCELERATE", "PRICING_TRIGGER"],
  ["ACCELERATE", "NURTURE"],
];
const MEASURES = { RESPONDED: "a reply or a meeting", MET: "a meeting" };
const STATUS: Record<ActionTest["result"]["status"], string> = {
  TOO_EARLY: "Too early for a result",
  RUNNING: "No clear difference yet",
  NO_CLEAR_DIFFERENCE: "No clear difference",
  BETTER: "The alternative does better",
  WORSE: "The alternative does worse",
  MORE_OPT_OUTS: "The alternative causes more opt-outs",
};
const ENDED: Record<string, string> = {
  STOPPED_BY_PERSON: "A person ended it.",
  WORSE: "harmoni ended it, because the alternative did worse.",
  MORE_OPT_OUTS: "harmoni ended it, because the alternative caused more opt-outs.",
};

const label = (action: NBAActionType) => ACTION_META[action].label;
export const percent = (share: number | null) => (share === null ? "none yet" : `${Math.round(share * 100)}%`);
export const points = (share: number) => `${share > 0 ? "+" : share < 0 ? "−" : ""}${Math.abs(share * 100).toFixed(1)}`;

function Result({ test }: { test: ActionTest }) {
  const { result } = test;
  const { outcome } = result;
  return (
    <div style={{ display: "grid", gap: 12 }}>
      <div>
        <strong style={{ fontWeight: 600 }}>{test.name}</strong>. Where the rules choose “{label(test.rule_action)}”, half of the accounts get “{label(test.alternative)}”. Started by {test.created_by} on{" "}
        {new Date(test.started_at).toLocaleDateString()}
        {test.ended_at && `, ended on ${new Date(test.ended_at).toLocaleDateString()}`}. {ENDED[result.ended_because ?? ""]}
      </div>
      <div>
        <Badge tone={result.status === "WORSE" || result.status === "MORE_OPT_OUTS" ? "warning" : "neutral"}>{STATUS[result.status]}</Badge>
      </div>
      <div>
        {result.accounts_with_result} of {test.accounts_needed} accounts needed have a result, {test.horizon} days after the recommendation. {!test.ended_at && "It can be read at any time without spoiling the test."}
      </div>
      {outcome.difference !== null && outcome.low !== null && outcome.high !== null && (
        <div>
          Accounts with {MEASURES[test.measure]}: {percent(outcome.rules)} with the rules and {percent(outcome.alternative)} with the alternative. Difference {points(outcome.difference)} points (95% interval: {points(outcome.low)} to {points(outcome.high)}).
        </div>
      )}
    </div>
  );
}

function Start({ onStart, isDemo }: { onStart: (test: NewActionTest) => void; isDemo: boolean }) {
  const [name, setName] = useState("");
  const [pair, setPair] = useState("0");
  const [measure, setMeasure] = useState<NewActionTest["measure"]>("RESPONDED");
  const [effect, setEffect] = useState("0.1");
  const [rule_action, alternative] = PAIRS[Number(pair)];
  return (
    <form
      style={{ display: "grid", gap: 16 }}
      onSubmit={(e) => {
        e.preventDefault();
        onStart({ name, rule_action, alternative, measure, effect: Number(effect) });
      }}
    >
      <Notice tone="info" title="These choices cannot change after the start">
        Each account gets a group at random and keeps it. Pauses, deal reviews and executive contact are never part of a test. harmoni ends the test if the alternative does harm.
      </Notice>
      <div style={{ display: "flex", gap: 12, alignItems: "end", flexWrap: "wrap" }}>
        <Field label="Name" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        <Select label="Actions to compare" value={pair} onChange={(e) => setPair(e.target.value)} options={PAIRS.map(([a, b], i) => ({ value: String(i), label: `${label(a)} or ${label(b)}` }))} />
        <Select label="Measure" value={measure} onChange={(e) => setMeasure(e.target.value as NewActionTest["measure"])} options={Object.entries(MEASURES).map(([value, m]) => ({ value, label: `Accounts with ${m}` }))} />
        <Select label="Smallest difference that matters" value={effect} onChange={(e) => setEffect(e.target.value)} options={["0.05", "0.1", "0.15", "0.2"].map((value) => ({ value, label: `Find ${Math.round(Number(value) * 100)} points or more` }))} />
        <Button type="submit" disabled={isDemo}>Start test</Button>
      </div>
    </form>
  );
}

export function ActionTestPanel() {
  const { token, isDemo, role } = useSession();
  const { data, error, refetch } = useLive(["experiments"], fetchTest, demoTest);
  const [isEnding, setEnding] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const canEdit = allows(role, "admin");

  if (error instanceof ApiError && error.status === 503)
    return <Notice tone="info" title="Tests are not enabled for this installation">Without them, harmoni cannot say which action caused a result.</Notice>;
  if (error) return <LoadError what="The test" error={error} onRetry={refetch} />;
  if (data === undefined) return <SkeletonCard />;

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
      setEnding(false);
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  const isRunning = data !== null && !data.ended_at;
  return (
    <Card>
      <div style={{ display: "grid", gap: 20, fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 }}>
        {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
        {data && <Result test={data} />}
        {!data && !canEdit && <Notice tone="info" title="No test is running">An admin can start one.</Notice>}
        {isRunning && canEdit && !isEnding && <div><Button variant="secondary" onClick={() => setEnding(true)}>End test</Button></div>}
        {isRunning && isEnding && (
          <Notice tone="warning" title="End the test?">
            The result so far is kept. The test cannot continue later.
            <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
              <Button variant="danger" disabled={isDemo} onClick={() => void run(() => endTest(token))}>End it</Button>
              <Button variant="secondary" onClick={() => setEnding(false)}>Keep it</Button>
            </div>
          </Notice>
        )}
        {!isRunning && canEdit && <Start isDemo={isDemo} onStart={(test) => void run(() => startTest(test, token))} />}
      </div>
    </Card>
  );
}
