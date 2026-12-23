"use client";

// BRAND.md: "Setup, Committee Map and Access Review".

import type { Route } from "next";
import Link from "next/link";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Card, LoadError, Page, type Tone } from "@/components/ui";
import { fetchSetup } from "@/lib/api/settings";
import { demoSetup } from "@/lib/demo/settings";
import { useLive } from "@/lib/hooks/useLive";
import type { SetupStep } from "@/lib/types";

const STATES: Record<SetupStep["state"], { tone: Tone; label: string }> = {
  DONE: { tone: "success", label: "done" },
  RUNNING: { tone: "info", label: "in progress" },
  PROBLEM: { tone: "warning", label: "needs attention" },
  OPEN: { tone: "neutral", label: "not started" },
};

const n = (value: number | null) => (value ?? 0).toLocaleString();

type Text = (step: SetupStep) => string;
const STEPS: Record<SetupStep["key"], { title: string; link: [Route, string]; text: Record<SetupStep["state"], Text> }> = {
  CRM: {
    title: "Connect HubSpot",
    link: ["/settings", "Open settings"],
    text: {
      DONE: () => "HubSpot is connected. harmoni reads activity records, not message content.",
      RUNNING: () => "",
      PROBLEM: () => "HubSpot no longer accepts the connection. An admin must connect it again.",
      OPEN: () => "An admin connects it in about a minute. harmoni reads activity records, not message content.",
    },
  },
  IMPORT: {
    title: "Import the last 90 days",
    link: ["/settings", "See the progress"],
    text: {
      DONE: (s) => `${n(s.count)} contacts with your accounts are stored.`,
      RUNNING: () => "The import runs. A large CRM can take a few hours.",
      PROBLEM: () => "Part of the import failed. The connection page shows which part.",
      OPEN: () => "It begins when HubSpot is connected.",
    },
  },
  ACCOUNTS: {
    title: "Match activity to accounts",
    link: ["/accounts", "Check the accounts"],
    text: {
      DONE: (s) => `${n(s.count)} of ${n(s.total)} records have no company yet.`,
      RUNNING: () => "",
      PROBLEM: (s) => `${n(s.count)} of ${n(s.total)} records have no company, so scores leave them out. Often a second email domain of a customer is missing.`,
      OPEN: () => "Accounts are created from the company domains in HubSpot.",
    },
  },
  AMOUNTS: {
    title: "Amounts on open deals",
    link: ["/priority", "Open the priority list"],
    text: {
      DONE: (s) => `${n(s.count)} of ${n(s.total)} open deals have an amount.`,
      RUNNING: () => "",
      PROBLEM: (s) => `Only ${n(s.count)} of ${n(s.total)} open deals have an amount. Without one, the priority list cannot rank the account.`,
      OPEN: () => "No open deal was found yet.",
    },
  },
  SCORES: {
    title: "First scores",
    link: ["/dashboard", "Open the portfolio"],
    text: {
      DONE: (s) => `${n(s.count)} of ${n(s.total)} accounts were scored in the last day.`,
      RUNNING: () => "Scores are computed every 30 minutes.",
      PROBLEM: () => "The last scores are older than a day. Tell your harmoni contact.",
      OPEN: () => "They need accounts first.",
    },
  },
  REPORT: {
    title: "Read the Coordination Gap Report",
    link: ["/report", "Open the report"],
    text: {
      DONE: () => "There is enough history. It shows whether uncoordinated contact is a problem for you.",
      RUNNING: () => "",
      PROBLEM: () => "",
      OPEN: (s) => `It needs at least ${n(s.total)} contacts. ${n(s.count)} are stored.`,
    },
  },
  PEOPLE: {
    title: "Invite your team",
    link: ["/settings", "Invite people"],
    text: {
      DONE: (s) => `${n(s.count)} people can sign in.`,
      RUNNING: (s) => `${n(s.total)} people have access, and ${n(s.count)} set a password.`,
      PROBLEM: () => "",
      OPEN: () => "Recommendations help only if the people who contact accounts see them.",
    },
  },
};

export default function SetupPage() {
  const { data, error, refetch } = useLive(["setup"], fetchSetup, demoSetup);
  const done = data?.steps.filter((s) => s.state === "DONE").length;
  return (
    <Page nav="Setup" title="Set up your" accent="workspace" subtitle={data && `${done} of ${data.steps.length} steps are done. The state comes from your data.`}>
      {error ? (
        <LoadError what="The setup" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <Card>
          <ol style={{ margin: 0, paddingLeft: 24, display: "grid", gap: 22, fontFamily: "var(--fb)", fontSize: 13, lineHeight: 1.65 }}>
            {data.steps.map((step) => {
              const { title, link, text } = STEPS[step.key];
              const state = STATES[step.state];
              return (
                <li key={step.key}>
                  <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
                    <strong style={{ fontWeight: 600 }}>{title}</strong>
                    <Badge tone={state.tone}>{state.label}</Badge>
                  </div>
                  <div>{text[step.state](step)}</div>
                  <Link href={link[0]}>{link[1]} →</Link>
                </li>
              );
            })}
          </ol>
        </Card>
      )}
    </Page>
  );
}
