"use client";

// BRAND.md: body sections, "Data States and Evidence".

import { HubSpotPanel } from "@/components/HubSpotPanel";
import { WebhookPanel } from "@/components/WebhookPanel";
import { Page, Section } from "@/components/ui";
import { useAuthStore } from "@/lib/store/auth";

export default function SettingsPage() {
  const tenantSlug = useAuthStore((s) => s.tenantSlug);
  return (
    <Page nav="Settings" title="Workspace" accent="settings" subtitle={tenantSlug ? `Workspace: ${tenantSlug}` : undefined}>
      <Section eyebrow="Data sources" title="CRM" accent="connection" description="Contacts with your accounts, from every team that uses the CRM.">
        <HubSpotPanel />
      </Section>
      <Section eyebrow="Outgoing events" title="Webhook" accent="delivery" description="Signed notifications when a recommendation or a severity changes. Failed deliveries are repeated for about 4 hours.">
        <WebhookPanel />
      </Section>
    </Page>
  );
}
