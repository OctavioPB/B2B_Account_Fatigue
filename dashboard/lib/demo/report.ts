// Fictional report and comparison for the demo.

import type { Benchmark, GapReport } from "@/lib/types";

const daysAgo = (d: number) => new Date(Date.now() - d * 86_400_000).toISOString();

export const DEMO_BENCHMARK: Benchmark = {
  segment: "ENTERPRISE",
  similar_accounts: 12,
  contacts_30d: 34,
  median_contacts_30d: 14,
  people_contacted_30d: 2,
  median_people_contacted_30d: 4,
  busier_than: 0.92,
};

export const demoGapReport = (): GapReport => ({
  period_start: daysAgo(90),
  period_end: daysAgo(0),
  accounts: 48,
  coverage: {
    contacts: 1912,
    accounts_contacted: 41,
    sender_known: 0.93,
    person_known: 0.88,
    first_contact: daysAgo(89),
    last_contact: daysAgo(0.1),
    systems: ["HUBSPOT", "HUBSPOT_MARKETING"],
    channels: ["EMAIL", "MEETING", "PHONE"],
  },
  overlaps: {
    accounts: 17,
    share_of_contacted: 0.415,
    weeks: 39,
    examples: [
      { domain: "nexbank.io", week: daysAgo(9), senders: 4, people: 3, contacts: 11, recipients: 2, channels: ["EMAIL", "PHONE"] },
      { domain: "cloudstack.io", week: daysAgo(16), senders: 3, people: 2, contacts: 8, recipients: 3, channels: ["EMAIL"] },
      { domain: "medcore.com", week: daysAgo(23), senders: 2, people: 1, contacts: 6, recipients: 1, channels: ["EMAIL"] },
    ],
  },
  single_contact: {
    accounts: 9,
    share_of_contacted: 0.22,
    examples: [
      { domain: "medcore.com", known: 6, contacts: 21, contacted_role: "VP Operations" },
      { domain: "cloudstack.io", known: 5, contacts: 14, contacted_role: "IT Director" },
    ],
  },
  contact_volume: {
    progressed: { deals: 14, median_contacts_per_week: 2.3 },
    lost_or_quiet: { deals: 11, median_contacts_per_week: 5.8 },
  },
  no_follow_up: {
    accounts: 4,
    examples: [
      { domain: "greenlogix.com", signal_at: daysAgo(12), source: "WEB", role: "CFO" },
      { domain: "nexbank.io", signal_at: daysAgo(19), source: "WEBINAR", role: null },
    ],
  },
});
