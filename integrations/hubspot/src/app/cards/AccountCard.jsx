// The card on a HubSpot company. It only shows what the API returns.

import React, { useCallback, useEffect, useState } from "react";
import {
  Alert,
  Button,
  DescriptionList,
  DescriptionListItem,
  Flex,
  Link,
  LoadingSpinner,
  StatusTag,
  Text,
  hubspot,
} from "@hubspot/ui-extensions";

const API = "https://api.harmoni.io/v1/integrations/hubspot/card";

const ACTIONS = {
  COOLDOWN: "Pause outreach",
  DEAL_REVIEW: "Review the deal",
  EXEC_ESCALATION: "Involve an executive",
  PRICING_TRIGGER: "Discuss pricing",
  ACCELERATE: "Move the deal forward",
  RE_ENGAGE: "Re-engage the committee",
  NURTURE: "Share useful content",
};

const date = (iso) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

hubspot.extend(({ actions }) => <AccountCard readProperties={actions.fetchCrmObjectProperties} />);

function AccountCard({ readProperties }) {
  const [state, setState] = useState({ status: "loading" });

  const load = useCallback(async () => {
    setState({ status: "loading" });
    try {
      const { domain } = await readProperties(["domain"]);
      if (!domain) {
        setState({ status: "unknown", reason: "This company has no domain name." });
        return;
      }
      // HubSpot signs the request and adds the portal
      const response = await hubspot.fetch(`${API}?domain=${encodeURIComponent(domain)}`, { method: "GET", timeout: 5000 });
      if (response.status === 404) setState({ status: "unknown", reason: "harmoni has no activity for this company." });
      else if (!response.ok) setState({ status: "failed" });
      else setState({ status: "ready", account: await response.json() });
    } catch {
      setState({ status: "failed" });
    }
  }, [readProperties]);

  useEffect(() => {
    void load();
  }, [load]);

  if (state.status === "loading") return <LoadingSpinner label="Loading" />;
  if (state.status === "unknown") return <Text>{state.reason}</Text>;
  if (state.status === "failed") {
    return (
      <Flex direction="column" gap="small">
        <Alert title="harmoni could not be reached" variant="warning">
          The limits are unknown. Wait before you contact this company.
        </Alert>
        <Button onClick={() => void load()}>Try again</Button>
      </Flex>
    );
  }

  const { account } = state;
  return (
    <Flex direction="column" gap="small">
      <StatusTag variant={account.available ? "success" : "warning"}>{account.available ? "Can be contacted" : "Wait"}</StatusTag>
      {!account.available && <Text>{account.reason}</Text>}
      <DescriptionList direction="column">
        {account.next_available_at && (
          <DescriptionListItem label="Available from">
            <Text>{date(account.next_available_at)}</Text>
          </DescriptionListItem>
        )}
        <DescriptionListItem label="Account fatigue">
          <Text>{account.fatigue_score === null ? "Not computed yet" : `${Math.round(account.fatigue_score)} of 100, ${account.fatigue_severity.toLowerCase()}`}</Text>
        </DescriptionListItem>
        <DescriptionListItem label="Contacts in 7 days">
          <Text>
            {account.units_used} of {account.units_limit} units
          </Text>
        </DescriptionListItem>
        {account.action_type && (
          <DescriptionListItem label="Recommended">
            <Text>
              {ACTIONS[account.action_type] ?? account.action_type}. {account.action_reason}
            </Text>
          </DescriptionListItem>
        )}
      </DescriptionList>
      <Link href={account.url}>Open in harmoni</Link>
    </Flex>
  );
}
