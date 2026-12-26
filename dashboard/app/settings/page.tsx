"use client";

import { AgentPanel } from "@/components/AgentPanel";
import { ContentPanel } from "@/components/ContentPanel";
import { HubSpotPanel } from "@/components/HubSpotPanel";
import { MessagesPanel } from "@/components/MessagesPanel";
import { PeoplePanel } from "@/components/PeoplePanel";
import { PlaybookPanel } from "@/components/PlaybookPanel";
import { WebhookPanel } from "@/components/WebhookPanel";
import { Page, Section } from "@/components/ui";
import { allows } from "@/lib/roles";
import { useAuthStore } from "@/lib/store/auth";

export default function SettingsPage() {
  const tenantSlug = useAuthStore((s) => s.tenantSlug);
  const role = useAuthStore((s) => s.role);
  return (
    <Page title="Workspace settings" subtitle={tenantSlug ? `Workspace: ${tenantSlug}` : undefined}>
      <Section title="CRM connection" description="Contacts with your accounts, from every team that uses the CRM.">
        <HubSpotPanel />
      </Section>
      {allows(role, "admin") && (
        <Section title="What harmoni sends" description="Everything is off until you turn it on.">
          <MessagesPanel />
        </Section>
      )}
      <Section title="Scores and pauses" description="Thresholds, weights and pause lengths. Changes apply from the next hourly run, and every score records the version it used.">
        <PlaybookPanel />
      </Section>
      {allows(role, "admin") && (
        <Section title="What agents can prepare" description="Agents read recorded activity and prepare work. People decide.">
          <AgentPanel />
        </Section>
      )}
      {allows(role, "revops") && <ContentPanel />}
      {allows(role, "admin") && (
        <Section title="People and roles">
          <PeoplePanel />
        </Section>
      )}
      <Section title="Webhook delivery" description="Signed notifications when a recommendation or a severity changes. Failed deliveries are repeated for about 4 hours.">
        <WebhookPanel />
      </Section>
    </Page>
  );
}
