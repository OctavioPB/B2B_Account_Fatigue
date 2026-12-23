// Fictional agent results for the demo. Written by hand, not by a model.

import type { AccountBrief, AgentRun, AgentSettings, ApprovedContent, Coverage, DataCheck, DealReview, PreparedText, Proposal } from "@/lib/types";

const ago = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString();
const item = (id: string, text: string, days: number, source: string) => ({ id, text, at: ago(days).slice(0, 10), source, source_ids: [] });

export const demoBrief = (): AccountBrief => ({
  is_enabled: true,
  state: "completed",
  error_code: null,
  run_id: "sample",
  created_at: ago(1),
  cost_usd: null,
  model: "sample text",
  brief: {
    status: "ok",
    changes: [
      { text: "Contacts rose from 9 to 21 in 30 days, while replies and meetings fell from 3 to 0.", evidence: ["E1", "E2", "E3", "E4"] },
      { text: "The finance executive has not replied or met in the last 30 days.", evidence: ["E5"] },
    ],
    importance: [{ text: "The deal is planned to close on 15 January, and the finance executive is silent.", evidence: ["E5", "E6"] }],
    questions: ["Who approves the budget now?", "Is the close date still agreed with the customer?"],
  },
  evidence: [
    item("E1", "Contacts sent in the last 30 days: 21", 1, "fct_outreach_touch"),
    item("E2", "Contacts sent in the 30 days before: 9", 31, "fct_outreach_touch"),
    item("E3", "Replies and meetings in the last 30 days: 0", 1, "fct_outreach_touch"),
    item("E4", "Replies and meetings in the 30 days before: 3", 31, "fct_outreach_touch"),
    item("E5", "Committee, finance executive: 1 known, 0 replied or met in the last 30 days", 1, "committee_members"),
    item("E6", "Deal open, amount 48,000 USD, close date 15 January", 20, "deals"),
  ],
  has_newer_activity: false,
  my_feedback: null,
});

export const demoAgentSettings = (): AgentSettings => ({
  is_enabled: true,
  monthly_budget_usd: 20,
  spent_usd: 0,
  completed: 0,
  average_cost_usd: null,
  levels: { CRM_TASK: 1, COMMITTEE_UPDATE: 1, MESSAGE_DRAFT: 1, CONTENT_KIT: 1, DATA_FIX: 1, PLAYBOOK_CHANGE: 1 },
  max_levels: { CRM_TASK: 2, COMMITTEE_UPDATE: 1, MESSAGE_DRAFT: 1, CONTENT_KIT: 1, DATA_FIX: 1, PLAYBOOK_CHANGE: 1 },
  auto_deal_review: false,
  feedback: [],
});

const finished = (): AgentRun => ({
  is_enabled: true,
  state: "completed",
  error_code: null,
  run_id: "sample",
  created_at: ago(1),
  cost_usd: null,
  model: null,
  evidence: [],
  has_newer_activity: false,
  my_feedback: null,
});

export const demoReview = (): DealReview => ({
  ...finished(),
  model: "sample text",
  output: {
    status: "ok",
    explanations: [
      {
        cause: "TOO_MANY_CONTACTS",
        statement: "The account may have stopped answering because contact more than doubled.",
        evidence_for: [{ text: "Contacts rose from 9 to 21 while replies fell from 3 to 0.", evidence: ["E1", "E2", "E3", "E4"] }],
        evidence_against: [{ text: "One person visited the pricing page this week.", evidence: ["E7"] }],
        settled_by: "Did anyone there ask us to write less?",
      },
      {
        cause: "SPONSOR_SILENT",
        statement: "The finance executive may no longer support the purchase.",
        evidence_for: [{ text: "The finance executive has not replied or met in the last 30 days.", evidence: ["E5"] }],
        evidence_against: [],
        settled_by: "Does the finance executive still own the budget?",
      },
    ],
    most_likely: "TOO_MANY_CONTACTS",
    missing: ["Is the close date still agreed with the customer?"],
    agenda: ["Who asked for the extra contacts?", "Who can speak with the finance executive?", "Do we move the close date?"],
  },
  evidence: [...demoBrief().evidence, item("E7", "Pricing page visited", 3, "raw_web_pageviews")],
  conclusion: null,
});

export const demoCoverage = (): Coverage => ({
  ...finished(),
  output: {
    status: "ok",
    known: 4,
    missing_departments: ["procurement", "legal"],
    has_senior: true,
    silent: [{ role: "finance executive", member_id: "m1", evidence: ["E1"] }],
    unreachable: [{ role: "technology manager", member_id: "m2", evidence: ["E2"] }],
  },
  evidence: [
    item("E1", "Finance executive: 8 contacts in 60 days, last reply on 2 October", 80, "fct_outreach_touch"),
    item("E2", "Email bounced, technology manager, and nothing was received later", 6, "fct_outreach_touch"),
  ],
});

export const demoDraft = (): PreparedText => ({ ...finished(), model: "sample text", output: { status: "ok", role: "finance executive" } });

export const demoKit = (): PreparedText => ({ ...finished(), model: "sample text", output: { status: "ok", roles: ["finance executive", "technology manager"] } });

export const demoDataCheck = (): DataCheck => ({ ...finished(), output: { status: "ok", findings: [] } });

const proposed = { run_id: "sample", action_id: null, content_hash: "sample", version: 1, edited_by: null, is_mine: false, result: {}, reason: null } as const;

/** Two open proposals, and one that was decided. */
export const demoProposals = (history: boolean): Proposal[] => {
  const open = { ...proposed, account_domain: "acme.com", state: "waiting_approval", created_at: ago(1), expires_at: ago(-6), decision: null, decided_by: null, decided_at: null } as const;
  if (history)
    return [
      {
        ...open,
        id: "s3",
        workflow: "COMMITTEE_COVERAGE",
        kind: "COMMITTEE_UPDATE",
        content: { member_id: "m2", role: "technology manager", change: "DEACTIVATE", reason: "BOUNCED" },
        editable: [],
        evidence: [],
        state: "rejected",
        decision: "REJECTED",
        reason: "WRONG_DATA",
        decided_by: "Sample user",
        decided_at: ago(2),
      },
    ];
  return [
    {
      ...open,
      id: "s1",
      workflow: "DEAL_REVIEW",
      kind: "CRM_TASK",
      content: { title: "Deal review: agenda", items: demoReview().output?.agenda ?? [] },
      editable: ["items", "title"],
      evidence: demoBrief().evidence.slice(0, 5),
    },
    {
      ...open,
      id: "s2",
      workflow: "RE_ENGAGEMENT",
      kind: "MESSAGE_DRAFT",
      content: {
        member_id: "m1",
        role: "finance executive",
        subject: "Our conversation in October",
        body: "Hello {first_name},\n\nIn October we spoke about your budget process. Is this still a topic for you, or should I speak with someone else?\n\nIf it is not a priority now, a short answer is enough.",
      },
      editable: ["body", "subject"],
      evidence: [item("E1", "Meeting held", 80, "fct_outreach_touch")],
    },
    {
      ...open,
      id: "s4",
      account_domain: null,
      workflow: "PLAYBOOK_ANALYST",
      kind: "PLAYBOOK_CHANGE",
      content: { base_version: 1, path: "churn_thresholds.high", before: 0.5, after: 0.55, decisions: 64, rejected_avoided: 9, accepted_lost: 1 },
      editable: [],
      evidence: [
        item("E1", "64 recommendations got a response in the last 90 days", 1, "nba_events"),
        item("E2", "11 times exec escalation was rejected: wrong timing", 1, "nba_events"),
      ],
    },
  ];
};

export const demoContent = (): ApprovedContent[] => [
  { id: "c1", title: "Security overview", body: "Data is encrypted in transit and at rest.", departments: ["technology", "legal"], created_by: "Sample user", created_at: ago(30) },
];
