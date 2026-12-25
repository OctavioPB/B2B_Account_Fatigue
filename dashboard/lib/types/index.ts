// Shared TypeScript types — mirror of api/models/schemas.py Pydantic contracts.

export type FatigueSeverity = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type ChurnRiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type NBAActionType =
  | "COOLDOWN"
  | "NURTURE"
  | "RE_ENGAGE"
  | "ACCELERATE"
  | "EXEC_ESCALATION"
  | "PRICING_TRIGGER"
  | "DEAL_REVIEW";

// ---------------------------------------------------------------------------
// Scores
// ---------------------------------------------------------------------------

export interface FatigueComponent {
  name: string;
  score: number;
  weight: number;
  weighted_score: number;
  breakdown: Record<string, unknown>;
}

export interface AccountFatigueScore {
  account_domain: string;
  score: number; // 0–100
  severity: FatigueSeverity;
  components: FatigueComponent[];
  is_over_threshold: boolean;
  computed_at: string; // ISO 8601
}

export type MissingEvidence = "NO_RECENT_SIGNALS" | "FEW_SIGNALS" | "FEW_ACTIVE_PEOPLE" | "ROLES_UNKNOWN";

/** The range holds about 80% of the probability, in the unit of the score. */
export interface ScoreEvidence {
  low: number;
  high: number;
  status: "enough" | "borderline" | "insufficient";
  missing: MissingEvidence[];
}

export interface RecoveryForecast {
  level: number;
  level_low: number;
  level_high: number;
  half_life_days: number;
  ready_at: string;
  ready_low: string;
  ready_high: string;
}

export interface RecoveryPoint {
  at: string;
  level: number;
  low: number;
  high: number;
}

export interface Recovery {
  account_domain: string;
  model_version: string;
  is_learned: boolean;
  sets_pauses: boolean;
  ready_level: number;
  current: RecoveryForecast;
  curve: RecoveryPoint[];
  without_plan: RecoveryForecast | null;
  with_plan: RecoveryForecast | null;
}

export interface PlannedContact {
  at: string;
  channel: "EMAIL" | "PHONE" | "LINKEDIN";
}

export interface IntentScore {
  account_domain: string;
  intent_score: number; // 0–100
  confidence: number;   // 0–1
  evidence?: ScoreEvidence | null;
  trained_on?: string | null;
  computed_at: string;
}

export interface ChurnPrediction {
  account_domain: string;
  churn_probability: number; // 0–1
  risk_level: ChurnRiskLevel;
  is_high_risk: boolean;
  signal_breakdown: Record<string, unknown>;
  evidence?: ScoreEvidence | null;
  trained_on?: string | null;
  time_to_loss?: { within_weeks: Record<string, number>; median_week: number | null } | null;
  computed_at: string;
}

// ---------------------------------------------------------------------------
// Next Best Action
// ---------------------------------------------------------------------------

export interface NextBestAction {
  id: string;
  account_domain: string;
  action_type: NBAActionType;
  priority: number;    // 1 (highest) – 7 (lowest)
  rationale: string;
  // Null when the score was missing or too old at decision time
  fatigue_score: number | null;
  intent_score: number | null;
  churn_probability: number | null;
  is_active: boolean;
  expires_at: string | null;
  created_at: string;
  response?: ActionResponse | null;
}

export type ResponseType = "ACCEPTED" | "CHANGED" | "REJECTED" | "EXECUTED";
export type RejectionReason = "WRONG_TIMING" | "ALREADY_DONE" | "MISSING_CONTEXT" | "WRONG_DATA" | "DISAGREE";

export interface ActionResponse {
  event_type: ResponseType;
  reason: RejectionReason | null;
  changed_to: NBAActionType | null;
  actor: string;
  created_at: string;
}

export interface ActionEvent {
  event_type: ResponseType | "SHOWN";
  reason?: RejectionReason;
  changed_to?: NBAActionType;
}

// ---------------------------------------------------------------------------
// Coordination Gap Report
// ---------------------------------------------------------------------------

export interface DealVolume {
  deals: number;
  median_contacts_per_week: number | null; // null for fewer than 5 deals
}

export interface GapReport {
  period_start: string;
  period_end: string;
  accounts: number;
  coverage: {
    contacts: number;
    accounts_contacted: number;
    sender_known: number | null;
    person_known: number | null;
    first_contact: string | null;
    last_contact: string | null;
    systems: string[];
    channels: string[];
  };
  overlaps: {
    accounts: number;
    share_of_contacted: number | null;
    weeks: number;
    examples: {
      domain: string;
      week: string;
      senders: number;
      people: number;
      contacts: number;
      recipients: number;
      channels: string[];
    }[];
  };
  single_contact: {
    accounts: number;
    share_of_contacted: number | null;
    examples: { domain: string; known: number; contacts: number; contacted_role: string | null }[];
  };
  contact_volume: { progressed: DealVolume; lost_or_quiet: DealVolume };
  no_follow_up: {
    accounts: number;
    examples: { domain: string; signal_at: string; source: string; role: string | null }[];
  };
}

export interface Benchmark {
  segment: string;
  similar_accounts: number;
  contacts_30d: number;
  median_contacts_30d: number;
  people_contacted_30d: number;
  median_people_contacted_30d: number;
  busier_than: number;
}

// ---------------------------------------------------------------------------
// Account
// ---------------------------------------------------------------------------

export interface AccountProfile {
  id: string;
  domain: string;
  display_name: string | null;
  industry: string | null;
  arr_band: string | null;
  employee_count: number | null;
  committee_size: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AccountListItem extends AccountProfile {
  fatigue_score: number | null;
  fatigue_severity: FatigueSeverity | null;
  intent_score: number | null;
  churn_probability: number | null;
  churn_risk_level: ChurnRiskLevel | null;
  action_type: NBAActionType | null;
  action_priority: number | null;
  /** Null while the action waits for a person. */
  action_response: ResponseType | null;
}

export interface SignalCoverage {
  sources_connected: string[];
  sources_missing: string[];
  members_known: number;
  members_with_activity: number;
}

export interface AccountSummary {
  account: AccountProfile;
  data_as_of: string | null;
  signal_coverage: SignalCoverage;
  fatigue: AccountFatigueScore | null;
  intent: IntentScore | null;
  churn: ChurnPrediction | null;
  current_nba: NextBestAction | null;
}

export interface AccountListResponse {
  items: AccountListItem[];
  total: number;
  page: number;
  page_size: number;
  has_next: boolean;
}

// ---------------------------------------------------------------------------
// Committee
// ---------------------------------------------------------------------------

export interface CommitteeRole {
  member_id: string;
  title: string | null;
  seniority: string;
  role_weight: number;
  email: number;
  web: number;
  webinar: number;
  crm: number;
}

export interface TimelineEvent {
  id: string;
  event_type: string;
  channel: string;
  direction: string;
  sender_type: string;
  is_probable_machine: boolean;
  occurred_at: string;
  member_title: string | null;
  member_seniority: string | null;
}

// ---------------------------------------------------------------------------
// People and playbook
// ---------------------------------------------------------------------------

export type Role = "viewer" | "seller" | "revops" | "admin";

export interface User {
  id: string;
  email: string;
  name: string;
  role: Role;
  is_active: boolean;
  has_password: boolean;
}

export interface Session {
  access_token: string;
  expires_in: number;
  tenant_slug: string;
  name: string;
  role: Role;
}

interface Levels {
  medium: number;
  high: number;
  critical: number;
}

export interface PlaybookSettings {
  fatigue_thresholds: Levels;
  fatigue_weights: Record<string, Record<string, number>>;
  churn_thresholds: Levels;
  pause_days: { high: number; critical: number };
  high_intent_score: number;
  role_weights: Record<string, number>;
  contact_budget: { account_per_week: number; person_per_week: number };
  team: { weekly_hours: number; hourly_cost: number };
  /** Part of the recommendations that may differ from the rules, to learn what helps. */
  variation_share: number;
}

export interface PlaybookVersion {
  version: number;
  settings: PlaybookSettings;
  note: string | null;
  created_by: string | null;
  created_at: string | null;
}

export interface Playbook extends PlaybookVersion {
  defaults: PlaybookSettings;
  limits: Record<string, { min: number; max: number }>;
}

interface PlaybookOutcome {
  fatigue_score: number;
  fatigue_severity: FatigueSeverity;
  churn_risk_level: ChurnRiskLevel | null;
  action_type: NBAActionType;
}

export interface PlaybookPreview {
  accounts: number;
  affected: number;
  role_weights_changed: boolean;
  examples: { domain: string; before: PlaybookOutcome; after: PlaybookOutcome }[];
}

// ---------------------------------------------------------------------------
// CRM connection
// ---------------------------------------------------------------------------

export interface ImportProgress {
  object_type: string;
  status: "RUNNING" | "DONE" | "FAILED";
  records: number;
  error: string | null;
  updated_at: string;
}

export interface CrmConnection {
  provider: string;
  status: "NOT_CONNECTED" | "ACTIVE" | "NEEDS_RECONNECT" | "DISCONNECTED";
  external_id: string | null;
  last_synced_at: string | null;
  last_sync_error: string | null;
  progress: ImportProgress[];
}

// ---------------------------------------------------------------------------
// Webhooks
// ---------------------------------------------------------------------------

export interface WebhookResponse {
  id: string;
  tenant_id: string;
  target_url: string;
  description: string | null;
  event_types: string[];
  is_active: boolean;
  failure_count: number;
  last_success_at: string | null;
  created_at: string;
}

export interface WebhookCreated extends WebhookResponse {
  signing_secret: string;
}

export interface WebhookDelivery {
  id: string;
  webhook_id: string;
  event_type: string;
  status: "pending" | "retrying" | "success" | "failed";
  http_status: number | null;
  attempt_count: number;
  delivered_at: string | null;
  error_detail: string | null;
  created_at: string;
}

// ---------------------------------------------------------------------------
// Signal ingestion
// ---------------------------------------------------------------------------

export type SignalType =
  | "email_open"
  | "email_click"
  | "email_reply"
  | "page_view"
  | "pricing_page_view"
  | "webinar_attend"
  | "video_view"
  | "crm_note"
  | "unsubscribe"
  | "spam_report"
  | "bounce";

export type SignalChannel = "email" | "web" | "webinar" | "crm" | "video";

// ---------------------------------------------------------------------------
// Outreach Governor
// ---------------------------------------------------------------------------

export type GovernorMode = "observe" | "warn" | "enforce";
export type GovernorDecision = "ALLOW" | "DELAY" | "DENY";
export type SenderKind = "AUTOMATION" | "AGENT" | "HUMAN_TOOL";

export interface GovernorLogEntry {
  id: string;
  created_at: string;
  sender: string;
  account_domain: string;
  channel: string;
  purpose: string;
  rule_id: string;
  reason: string;
  evaluated: GovernorDecision;
  decision: GovernorDecision;
  retry_at: string | null;
  override_reason: string | null;
}

export interface GovernorOverview {
  mode: GovernorMode;
  since: string;
  requests: number;
  within_limits: number;
  delayed: number;
  denied: number;
  overrides: number;
  essential: number;
  budgets: { account_domain: string; units_used: number; units_limit: number; paused_until: string | null }[];
  upcoming: {
    id: string;
    account_domain: string;
    channel: string;
    purpose: string;
    sender: string;
    created_at: string;
    expires_at: string;
  }[];
  conflicts: GovernorLogEntry[];
  override_list: GovernorLogEntry[];
  bypasses: {
    total: number;
    contacts: number;
    by_sender: { sender_system: string; sender_type: string; contacts: number; accounts: number }[];
    examples: {
      account_domain: string;
      channel: string;
      sender_system: string;
      sender_type: string;
      occurred_at: string;
      role: string | null;
    }[];
  };
}

export interface Comparison {
  id: string;
  name: string;
  control_share: number;
  created_by: string;
  started_at: string;
  treatment: number;
  control: number;
}

export interface NewSender {
  name: string;
  kind: SenderKind;
  channels: string[];
  purposes: string[];
  daily_limit: number | null;
}

export interface Sender extends NewSender {
  id: string;
  rate_limit_rpm: number;
  is_active: boolean;
  created_by: string;
  created_at: string;
  requests_7d: number;
  within_limits_7d: number;
  essential_7d: number;
  last_request_at: string | null;
}

// ---------------------------------------------------------------------------
// Messages to other systems and agents
// ---------------------------------------------------------------------------

export type ConnectionStatus = "NOT_CONNECTED" | "ACTIVE" | "NEEDS_RECONNECT" | "DISCONNECTED";

export interface SlackConnection {
  status: ConnectionStatus;
  team_name: string | null;
}

export interface MessageChoices {
  slack_channel: string | null;
  slack_alerts: boolean;
  slack_summary: boolean;
  summary_user_ids: string[];
  hubspot_tasks: boolean;
  hubspot_state: boolean;
}

export interface MessageSettings extends MessageChoices {
  hubspot_can_write_tasks: boolean;
  hubspot_can_write_state: boolean;
  email_configured: boolean;
  failed_deliveries: number;
  last_error: string | null;
}

export interface AgentRequest {
  client_name: string;
  redirect_host: string;
  permissions: string[];
}

// ---------------------------------------------------------------------------
// Value Ledger
// ---------------------------------------------------------------------------

export type Activity =
  | "contacts"
  | "recommendations"
  | "accepted"
  | "rejected"
  | "pauses"
  | "held_back"
  | "over_limit_allowed"
  | "overrides"
  | "opt_outs";

export interface AssociationGroup {
  recommendations: number;
  replied: number;
  share: number | null;
}

export interface ValueReport {
  period_start: string;
  period_end: string;
  is_complete: boolean;
  activity: Record<Activity, number>;
  association: { horizon_days: number; followed: AssociationGroup; not_followed: AssociationGroup };
  comparison: {
    name: string;
    started_at: string;
    enforced_at: string | null;
    until: string;
    min_accounts: number;
    treatment: number;
    control: number;
    contacts_per_week: { treatment: number; control: number } | null;
    metrics: {
      metric: "replied" | "met" | "opted_out";
      is_primary: boolean;
      treatment: number;
      control: number;
      difference: number;
      low: number;
      high: number;
      is_conclusive: boolean;
    }[];
  } | null;
}

export interface LedgerRecord {
  source: string;
  id: string;
  account_domain: string;
  at: string;
  detail: string | null;
}

// ---------------------------------------------------------------------------
// Agent workflows
// ---------------------------------------------------------------------------

export interface AgentSettings {
  is_enabled: boolean;
  monthly_budget_usd: number;
  spent_usd: number;
  completed: number;
  average_cost_usd: number | null;
  levels: Record<ProposalKind, number>;
  max_levels: Record<ProposalKind, number>;
  auto_deal_review: boolean;
  feedback: { workflow: string; useful: number; not_useful: number }[];
}

export type AgentSettingsChange = Pick<AgentSettings, "is_enabled" | "monthly_budget_usd" | "levels" | "auto_deal_review">;

export interface BriefClaim {
  text: string;
  evidence: string[];
}

export interface AgentEvidence {
  id: string;
  text: string;
  at: string;
  source: string;
  source_ids: string[];
}

/** The latest finished result, and the state of a newer request. */
export interface AgentRun {
  is_enabled: boolean;
  state: "queued" | "running" | "completed" | "failed" | "expired" | null;
  error_code: string | null;
  run_id: string | null;
  created_at: string | null;
  cost_usd: number | null;
  model: string | null;
  evidence: AgentEvidence[];
  has_newer_activity: boolean;
  my_feedback: boolean | null;
}

export interface AccountBrief extends AgentRun {
  brief: { status: "ok" | "insufficient_evidence"; changes: BriefClaim[]; importance: BriefClaim[]; questions: string[] } | null;
}

export type DealCause =
  | "TOO_MANY_CONTACTS"
  | "SPONSOR_SILENT"
  | "OPT_OUT"
  | "DEAL_DELAYED"
  | "FEW_CONTACTS_KNOWN"
  | "LOW_INTEREST"
  | "NO_REAL_PROBLEM"
  | "OTHER";
export type DealDecision = "CONTINUE" | "CHANGE_APPROACH" | "PAUSE" | "CLOSE_LOST";
export type LossReason =
  | "NO_BUDGET"
  | "COMPETITOR"
  | "NO_DECISION"
  | "SPONSOR_LEFT"
  | "TIMING"
  | "PRODUCT_FIT"
  | "TOO_MUCH_CONTACT"
  | "OTHER";

export interface Conclusion {
  decision: DealDecision;
  cause: DealCause;
  loss_reason?: LossReason | null;
}

export interface DealReview extends AgentRun {
  output: {
    status: "ok" | "insufficient_evidence";
    explanations: { cause: DealCause; statement: string; evidence_for: BriefClaim[]; evidence_against: BriefClaim[]; settled_by: string }[];
    most_likely: DealCause | "UNCLEAR";
    missing: string[];
    agenda: string[];
  } | null;
  conclusion: (Conclusion & { actor: string; created_at: string }) | null;
}

interface PersonFinding {
  role: string;
  member_id: string;
  evidence: string[];
}

export interface Coverage extends AgentRun {
  output: {
    status: "ok" | "insufficient_evidence";
    known: number;
    missing_departments: string[];
    has_senior: boolean;
    silent: PersonFinding[];
    unreachable: PersonFinding[];
  } | null;
}

export interface PreparedText extends AgentRun {
  output: { status: "ok" | "insufficient_evidence" | "nobody_reachable"; role?: string; roles?: string[] } | null;
}

export interface DataCheck extends AgentRun {
  output: {
    status: "ok" | "problems";
    findings: { code: string; source: string; fix: string; evidence: string[] }[];
  } | null;
}

export type ProposalKind = "CRM_TASK" | "COMMITTEE_UPDATE" | "MESSAGE_DRAFT" | "CONTENT_KIT" | "DATA_FIX" | "PLAYBOOK_CHANGE";

export interface KitPiece {
  role: string;
  points: BriefClaim[];
}

type ProposalContent =
  | { kind: "CRM_TASK"; content: { title: string; items: string[] } }
  | { kind: "COMMITTEE_UPDATE"; content: { member_id: string; role: string; change: "DEACTIVATE" | "REACTIVATE"; reason: "BOUNCED" | "REPLIED" } }
  | { kind: "MESSAGE_DRAFT"; content: { member_id: string; role: string; subject: string; body: string } }
  | { kind: "CONTENT_KIT"; content: { summary: BriefClaim[]; pieces: KitPiece[] } }
  | { kind: "DATA_FIX"; content: { fix: "IMPORT_AGAIN"; object_types: string[] } }
  | {
      kind: "PLAYBOOK_CHANGE";
      content: { base_version: number; path: string; before: number; after: number; decisions: number; rejected_avoided: number; accepted_lost: number };
    };

export type Proposal = ProposalContent & {
  id: string;
  run_id: string;
  workflow: string;
  account_domain: string | null;
  action_id: string | null;
  /** Sent back with a decision, so that it counts only for the text on the screen. */
  content_hash: string;
  version: number;
  editable: string[];
  edited_by: string | null;
  state: "waiting_approval" | "approved" | "rejected" | "done" | "failed" | "expired";
  result: { send_before?: string; warning?: string | null; error?: string };
  is_mine: boolean;
  evidence: AgentEvidence[];
  created_at: string;
  expires_at: string;
  decision: "APPROVED" | "REJECTED" | "WITHDRAWN" | null;
  reason: RejectionReason | null;
  decided_by: string | null;
  decided_at: string | null;
};

export interface ApprovedContent {
  id: string;
  title: string;
  body: string;
  departments: string[];
  created_by: string;
  created_at: string;
}

export type BriefProblem = "WRONG" | "NOTHING_NEW" | "MISSING" | "UNCLEAR";

// ---------------------------------------------------------------------------
// Priority and tests
// ---------------------------------------------------------------------------

export interface PriorityItem {
  account_domain: string;
  account_name: string | null;
  action_type: NBAActionType;
  status: "THIS_WEEK" | "LATER" | "ACCEPTED" | "LEAVE" | "PAUSED" | "UNKNOWN";
  reason: "NO_EFFECT" | "FATIGUE" | "COST" | "NO_AMOUNT" | "NO_RISK" | null;
  amount: number | null;
  fatigue_score: number | null;
  evidence: string | null;
  until: string;
  net_value: number | null;
  risk_before: number | null;
  risk_after: number | null;
  is_measured: boolean | null;
  hours: number | null;
  gain: number | null;
  time_cost: number | null;
  fatigue_cost: number | null;
}

export interface ActionEffect {
  action: NBAActionType;
  reference: NBAActionType;
  outcome: "responded" | "opted_out" | "lost";
  horizon_days: number;
  computed_at: string;
  decisions: number;
  accounts: number;
  estimate: number | null;
  low: number | null;
  high: number | null;
  problem: "TOO_FEW_ACCOUNTS" | "TOO_FEW_EVENTS" | "GROUPS_NOT_COMPARABLE" | null;
}

export interface Priority {
  computed_at: string;
  weekly_hours: number;
  hourly_cost: number;
  hours_used: number;
  contact_harm: number;
  items: PriorityItem[];
  effects: ActionEffect[];
  assumptions: { action_type: NBAActionType; hours: number; risk_reduction: number }[];
}

export interface NewActionTest {
  name: string;
  rule_action: NBAActionType;
  alternative: NBAActionType;
  measure: "RESPONDED" | "MET";
  effect: number;
}

interface MeasureResult {
  alternative: number | null;
  rules: number | null;
  difference: number | null;
  low: number | null;
  high: number | null;
}

export interface ActionTest extends NewActionTest {
  id: string;
  horizon: number;
  accounts_needed: number;
  created_by: string;
  started_at: string;
  ended_at: string | null;
  result: {
    status: "TOO_EARLY" | "RUNNING" | "NO_CLEAR_DIFFERENCE" | "BETTER" | "WORSE" | "MORE_OPT_OUTS";
    accounts: number;
    accounts_with_result: number;
    outcome: MeasureResult;
    opted_out: MeasureResult;
    ended_because: string | null;
  };
}

// ---------------------------------------------------------------------------
// Setup, committee map and access reviews
// ---------------------------------------------------------------------------

export interface SetupStep {
  key: "CRM" | "IMPORT" | "ACCOUNTS" | "AMOUNTS" | "SCORES" | "REPORT" | "PEOPLE";
  state: "DONE" | "RUNNING" | "PROBLEM" | "OPEN";
  count: number | null;
  total: number | null;
}

export interface Setup {
  steps: SetupStep[];
  is_complete: boolean;
}

export interface CommitteePerson {
  role: string;
  is_senior: boolean;
  state: "REACHED" | "SILENT" | "NOT_CONTACTED" | "UNREACHABLE";
  contacts: number;
  last_reply: string | null;
}

export interface CommitteeMapData {
  days: number;
  departments: { department: string | null; is_expected: boolean; people: CommitteePerson[] }[];
}

export interface AccessReview {
  people: { id: string; name: string; email: string; role: Role; last_login_at: string | null; created_at: string; findings: ("UNUSED" | "NEVER_SIGNED_IN")[] }[];
  history: { created_at: string; reviewed_by: string; people: number }[];
  is_due: boolean;
}
