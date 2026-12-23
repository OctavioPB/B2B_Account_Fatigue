"use client";

// BRAND.md: "Settings Forms". A change is previewed before it can be saved.

import { useState } from "react";
import { ACTION_META } from "@/components/NBAActionCard";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, Table, errorText } from "@/components/ui";
import { fetchPlaybook, fetchVersions, previewPlaybook, savePlaybook } from "@/lib/api/playbook";
import { demoPlaybook, demoVersions } from "@/lib/demo/settings";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { allows } from "@/lib/roles";
import type { PlaybookPreview, PlaybookSettings } from "@/lib/types";

const GROUPS: { title: string; fields: { path: string; label: string; step?: number }[] }[] = [
  {
    title: "Fatigue score that starts each severity",
    fields: [
      { path: "fatigue_thresholds.medium", label: "Medium" },
      { path: "fatigue_thresholds.high", label: "High" },
      { path: "fatigue_thresholds.critical", label: "Critical" },
    ],
  },
  {
    title: "Pause and intent",
    fields: [
      { path: "pause_days.high", label: "Pause at high fatigue, days" },
      { path: "pause_days.critical", label: "Pause at critical fatigue, days" },
      { path: "high_intent_score", label: "High intent from" },
    ],
  },
  {
    title: "Contact limits in any 7 days",
    fields: [
      { path: "contact_budget.account_per_week", label: "Units per account" },
      { path: "contact_budget.person_per_week", label: "Units per person" },
    ],
  },
  {
    title: "Team time for the priority list",
    fields: [
      { path: "team.weekly_hours", label: "Hours per week" },
      { path: "team.hourly_cost", label: "Cost of an hour, US dollars" },
    ],
  },
  {
    title: "Learning which action helps",
    fields: [{ path: "variation_share", label: "Share chosen at random between acceptable actions", step: 0.01 }],
  },
  {
    title: "Churn probability that starts each level",
    fields: [
      { path: "churn_thresholds.medium", label: "Medium", step: 0.01 },
      { path: "churn_thresholds.high", label: "High", step: 0.01 },
      { path: "churn_thresholds.critical", label: "Critical", step: 0.01 },
    ],
  },
];

type Tree = { [key: string]: number | Tree };

function read(settings: PlaybookSettings, path: string): number {
  return path.split(".").reduce<number | Tree>((node, key) => (node as Tree)[key], settings as unknown as Tree) as number;
}

export function write(settings: PlaybookSettings, path: string, value: number): PlaybookSettings {
  const copy = structuredClone(settings);
  const keys = path.split(".");
  const last = keys.pop() as string;
  const parent = keys.reduce<Tree>((node, key) => node[key] as Tree, copy as unknown as Tree);
  parent[last] = value;
  return copy;
}

const words = (name: string) => name.replace(/_/g, " ").toLowerCase();
const heading: React.CSSProperties = { fontFamily: "var(--fb)", fontSize: 13, fontWeight: 600, margin: "0 0 12px" };
const grid: React.CSSProperties = { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: 16, marginBottom: 28 };

export function PlaybookPanel() {
  const { token, isDemo, role } = useSession();
  const { data, error, refetch } = useLive(["playbook"], fetchPlaybook, demoPlaybook);
  const versions = useLive(["playbook", "versions"], fetchVersions, demoVersions);
  const [draft, setDraft] = useState<PlaybookSettings | null>(null);
  const [preview, setPreview] = useState<PlaybookPreview | null>(null);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  if (error) return <LoadError what="The playbook" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;

  const settings = draft ?? data.settings;
  const canEdit = allows(role, "revops");
  const change = (next: PlaybookSettings | null) => {
    setDraft(next);
    setPreview(null);
    setProblem(null);
  };
  const number = (path: string, label: string, step = 1, limitPath = path) => {
    const limit = data.limits[limitPath] ?? { min: 0, max: 1 };
    return (
      <Field
        key={path}
        label={label}
        type="number"
        step={step}
        min={limit.min}
        max={limit.max}
        disabled={!canEdit}
        hint={`Allowed: ${limit.min} to ${limit.max}`}
        value={Number.isNaN(read(settings, path)) ? "" : read(settings, path)}
        onChange={(e) => change(write(settings, path, e.target.valueAsNumber))}
      />
    );
  };

  async function run(action: () => Promise<void>) {
    setProblem(null);
    try {
      await action();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 20 }}>
      <Card>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => setPreview(await previewPlaybook(settings, token)));
          }}
        >
          {GROUPS.map((group) => (
            <div key={group.title}>
              <h3 style={heading}>{group.title}</h3>
              <div style={grid}>{group.fields.map((f) => number(f.path, f.label, f.step))}</div>
            </div>
          ))}
          <details style={{ marginBottom: 20 }}>
            <summary style={{ ...heading, cursor: "pointer" }}>Weights</summary>
            {Object.entries(settings.fatigue_weights).map(([segment, weights]) => {
              const total = Math.round(Object.values(weights).reduce((a, b) => a + b, 0) * 100);
              return (
                <div key={segment}>
                  <h3 style={heading}>
                    Fatigue, {segment === "DEFAULT" ? "size unknown" : words(segment)}{" "}
                    <Badge tone={total === 100 ? "success" : "error"}>total {total}%</Badge>
                  </h3>
                  <div style={grid}>
                    {Object.keys(weights).map((name) =>
                      number(`fatigue_weights.${segment}.${name}`, words(name), 0.01, `fatigue_weights.${name}`),
                    )}
                  </div>
                </div>
              );
            })}
            <h3 style={heading}>Influence of each role on intent</h3>
            <div style={grid}>
              {Object.keys(settings.role_weights).map((name) => number(`role_weights.${name}`, words(name), 0.05, "role_weights"))}
            </div>
          </details>
          {canEdit && (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <Button type="submit" disabled={isDemo || !draft}>Preview change</Button>
              <Button variant="secondary" disabled={!draft} onClick={() => change(null)}>Discard</Button>
              <Button variant="secondary" onClick={() => change(data.defaults)}>Load defaults</Button>
            </div>
          )}
        </form>
      </Card>
      {problem && <Notice tone="error" title="The change was not accepted">{problem}</Notice>}
      {preview && (
        <Notice tone="info" title={`This change would affect ${preview.affected} of ${preview.accounts} accounts`}>
          {preview.role_weights_changed && <p>Intent scores will also change after the next run. The preview does not include that.</p>}
          <ul style={{ margin: "8px 0", paddingLeft: 18 }}>
            {preview.examples.slice(0, 10).map(({ domain, before, after }) => (
              <li key={domain}>
                {domain}: fatigue {words(before.fatigue_severity)} → {words(after.fatigue_severity)}, {ACTION_META[before.action_type].label} → {ACTION_META[after.action_type].label}
              </li>
            ))}
          </ul>
          <div style={{ display: "flex", gap: 12, alignItems: "end", flexWrap: "wrap" }}>
            <Field label="Reason (optional)" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
            <Button
              onClick={() =>
                void run(async () => {
                  await savePlaybook({ base_version: data.version, settings, note: note || null }, token);
                  change(null);
                  setNote("");
                  refetch();
                  versions.refetch();
                })
              }
            >
              Save as version {data.version + 1}
            </Button>
          </div>
        </Notice>
      )}
      {versions.data && (
        <Table
          label="Playbook versions"
          head={["Version", "Saved", "By", "Reason", ""]}
          rows={versions.data.map((v) => ({
            key: String(v.version),
            cells: [
              <span key="v">
                {v.version} {v.version === data.version && <Badge tone="success">current</Badge>}
              </span>,
              v.created_at ? new Date(v.created_at).toLocaleString() : "—",
              v.created_by ?? "—",
              v.note ?? "—",
              v.version !== data.version && canEdit && (
                <Button key="b" variant="secondary" onClick={() => change(v.settings)}>Load</Button>
              ),
            ],
          }))}
        />
      )}
    </div>
  );
}
