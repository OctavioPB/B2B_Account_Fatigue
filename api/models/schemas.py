"""Pydantic v2 request/response schemas for the harmoni REST API.

All responses roll up to the Account entity (domain key) — never return
contact-level data without account context (account-first rule).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from agents.deal_review import Cause
from agents.proposals import Kind
from governor.rules import Channel, Decision, Mode, Purpose
from orchestrator.decision_log import REJECTION_REASONS
from orchestrator.models import ActionType
from scoring.models import FatigueSeverity
from scoring.playbook import Playbook
from storage.users import MIN_PASSWORD_LENGTH

# ---------------------------------------------------------------------------
# Shared base
# ---------------------------------------------------------------------------


class _BaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


# ---------------------------------------------------------------------------
# Scores
# ---------------------------------------------------------------------------


class SignalCoverage(_BaseResponse):
    """How complete the evidence behind the scores is."""

    sources_connected: list[str] = Field(description="Sources with events in the last 90 days")
    sources_missing: list[str]
    members_known: int
    members_with_activity: int


class FatigueComponentResponse(_BaseResponse):
    name: str
    score: float = Field(ge=0.0, le=100.0)
    weight: float = Field(ge=0.0, le=1.0)
    weighted_score: float
    breakdown: dict[str, Any] = Field(default_factory=dict)


class FatigueScoreResponse(_BaseResponse):
    account_domain: str
    score: float = Field(ge=0.0, le=100.0)
    severity: str = Field(description="LOW | MEDIUM | HIGH | CRITICAL")
    data_as_of: datetime | None = None
    signal_coverage: SignalCoverage | None = None
    components: list[FatigueComponentResponse] = Field(default_factory=list)
    is_over_threshold: bool
    computed_at: datetime


class ScoreEvidence(_BaseResponse):
    """How sure a score is. The unit is the one of the score."""

    low: float
    high: float
    status: Literal["enough", "borderline", "insufficient"]
    missing: list[str] = Field(
        default_factory=list,
        description="NO_RECENT_SIGNALS | FEW_SIGNALS | FEW_ACTIVE_PEOPLE | ROLES_UNKNOWN",
    )


class TimeToLoss(_BaseResponse):
    """Probability that an open deal is lost within a number of weeks."""

    within_weeks: dict[str, float]
    median_week: int | None = None


class IntentScoreResponse(_BaseResponse):
    account_domain: str
    intent_score: float = Field(ge=0.0, le=100.0, description="0–100 account-level intent score")
    data_as_of: datetime | None = None
    signal_coverage: SignalCoverage | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: ScoreEvidence | None = None
    trained_on: str | None = Field(None, description="SYNTHETIC | TENANT")
    computed_at: datetime


class ChurnPredictionResponse(_BaseResponse):
    account_domain: str
    churn_probability: float = Field(ge=0.0, le=1.0)
    risk_level: str = Field(description="LOW | MEDIUM | HIGH | CRITICAL")
    is_high_risk: bool
    signal_breakdown: dict[str, Any] = Field(default_factory=dict)
    evidence: ScoreEvidence | None = None
    trained_on: str | None = Field(None, description="SYNTHETIC | TENANT")
    time_to_loss: TimeToLoss | None = None
    computed_at: datetime


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


class RecoveryForecast(_BaseResponse):
    """Contact load and the expected date. The ranges hold 80% of the probability."""

    level: float = Field(description="0-100. An account at its usual contact rate is at 50")
    level_low: float
    level_high: float
    half_life_days: float
    ready_at: datetime
    ready_low: datetime
    ready_high: datetime


class RecoveryPoint(_BaseResponse):
    at: datetime
    level: float
    low: float
    high: float


class RecoveryResponse(_BaseResponse):
    account_domain: str
    model_version: str = Field(description="'built-in' has hand-set values")
    is_learned: bool = Field(description="The half-life was learned from this account's replies")
    sets_pauses: bool = Field(description="False: pauses keep the fixed length of the playbook")
    ready_level: float
    current: RecoveryForecast
    curve: list[RecoveryPoint]
    without_plan: RecoveryForecast | None = None
    with_plan: RecoveryForecast | None = None


class PlannedContact(BaseModel):
    at: datetime
    channel: Literal["EMAIL", "PHONE", "LINKEDIN"] = "EMAIL"


class WhatIfRequest(BaseModel):
    contacts: list[PlannedContact] = Field(min_length=1, max_length=20)


# ---------------------------------------------------------------------------
# Next Best Action
# ---------------------------------------------------------------------------


class NBAResponse(_BaseResponse):
    id: UUID
    account_domain: str
    action_type: str
    priority: int
    rationale: str
    # Null when the score was missing or too old at decision time
    fatigue_score: float | None = None
    intent_score: float | None = None
    churn_probability: float | None = None
    is_active: bool
    expires_at: datetime | None = None
    created_at: datetime
    response: ActionEventResponse | None = Field(None, description="Last response of a person")


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------


class AccountProfileResponse(_BaseResponse):
    id: UUID
    domain: str
    display_name: str | None = None
    industry: str | None = None
    arr_band: str | None = Field(
        None, description="STARTUP | SMB | MID_MARKET | ENTERPRISE | LARGE_ENTERPRISE"
    )
    employee_count: int | None = None
    committee_size: int = Field(0, description="Number of tracked BuyingCommittee members")
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AccountListItem(AccountProfileResponse):
    """An account with its latest scores. A null score has not been computed."""

    fatigue_score: float | None = None
    fatigue_severity: str | None = None
    intent_score: float | None = None
    churn_probability: float | None = None
    churn_risk_level: str | None = None
    action_type: str | None = None
    action_priority: int | None = Field(None, description="1 is the most urgent, 7 the least")
    action_response: str | None = Field(
        None, description="Last response of a person. Null while the action waits for one"
    )


class TimelineEventResponse(_BaseResponse):
    """A contact or a response, described by role and never by name."""

    id: str
    event_type: str
    channel: str
    direction: str
    sender_type: str
    is_probable_machine: bool
    occurred_at: datetime
    member_title: str | None = None
    member_seniority: str | None = None


class CommitteeRoleResponse(_BaseResponse):
    """Engagement of one committee role in the last 30 days."""

    member_id: UUID
    title: str | None = None
    seniority: str
    role_weight: float
    email: int
    web: int
    webinar: int
    crm: int


class CommitteePerson(_BaseResponse):
    role: str
    is_senior: bool
    state: Literal["REACHED", "SILENT", "NOT_CONTACTED", "UNREACHABLE"]
    contacts: int
    last_reply: datetime | None


class CommitteeDepartment(_BaseResponse):
    department: str | None
    is_expected: bool
    people: list[CommitteePerson]


class CommitteeMapResponse(_BaseResponse):
    """Known people by department and role, without names."""

    days: int
    departments: list[CommitteeDepartment]


class AccountSummaryResponse(_BaseResponse):
    """Composite view of an account's current health signals."""

    account: AccountProfileResponse
    data_as_of: datetime | None = Field(None, description="When the newest event arrived")
    signal_coverage: SignalCoverage
    fatigue: FatigueScoreResponse | None = None
    intent: IntentScoreResponse | None = None
    churn: ChurnPredictionResponse | None = None
    current_nba: NBAResponse | None = None


class AccountListResponse(_BaseResponse):
    items: list[AccountListItem]
    total: int
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=200)
    has_next: bool


# ---------------------------------------------------------------------------
# Signal ingestion
# ---------------------------------------------------------------------------


SignalType = Literal[
    "email_open",
    "email_click",
    "email_reply",
    "page_view",
    "pricing_page_view",
    "webinar_attend",
    "video_view",
    "crm_note",
    "unsubscribe",
    "spam_report",
    "bounce",
]


class SignalIngestRequest(BaseModel):
    member_email: EmailStr = Field(description="Email of the CommitteeMember emitting the signal")
    signal_type: SignalType
    channel: str = Field(description="Source channel: email | web | webinar | crm | video")
    occurred_at: AwareDatetime
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("member_email")
    @classmethod
    def lowercase_email(cls, v: str) -> str:
        return v.lower()


class SignalIngestResponse(_BaseResponse):
    accepted: bool
    signal_id: UUID
    account_domain: str
    message: str = "Signal accepted for processing"


# ---------------------------------------------------------------------------
# Tenant management
# ---------------------------------------------------------------------------


class TenantCreateRequest(BaseModel):
    slug: str = Field(
        min_length=2,
        max_length=45,
        pattern=r"^[a-z0-9][a-z0-9\-]*[a-z0-9]$",
        description="URL-safe lowercase slug, e.g. 'acme-corp'",
    )
    display_name: str = Field(min_length=1, max_length=255)
    plan: str = Field(default="starter", pattern=r"^(starter|growth|enterprise)$")
    rate_limit_rpm: int = Field(default=60, ge=10, le=6000)


class TenantResponse(_BaseResponse):
    id: UUID
    slug: str
    display_name: str
    schema_name: str
    plan: str
    is_active: bool
    rate_limit_rpm: int
    created_at: datetime


# ---------------------------------------------------------------------------
# Webhook management
# ---------------------------------------------------------------------------

_VALID_EVENT_TYPES = {
    "nba.created",
    "nba.superseded",
    "fatigue.critical",
    "fatigue.high",
    "cooldown.set",
    "cooldown.cleared",
    "churn.high",
    "churn.critical",
}


class WebhookRegisterRequest(BaseModel):
    target_url: str = Field(description="HTTPS URL that will receive POST payloads")
    description: str | None = Field(None, max_length=500)
    event_types: list[str] = Field(min_length=1, description="List of event types to subscribe to")

    @field_validator("target_url")
    @classmethod
    def must_be_https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("target_url must use HTTPS")
        return v

    @field_validator("event_types")
    @classmethod
    def validate_event_types(cls, v: list[str]) -> list[str]:
        invalid = set(v) - _VALID_EVENT_TYPES
        if invalid:
            raise ValueError(f"Unknown event types: {invalid}. Valid: {sorted(_VALID_EVENT_TYPES)}")
        return list(set(v))  # deduplicate


class WebhookResponse(_BaseResponse):
    id: UUID
    tenant_id: UUID
    target_url: str
    description: str | None = None
    event_types: list[str]
    is_active: bool
    failure_count: int
    last_success_at: datetime | None = None
    created_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    """Returned once, when the webhook is created."""

    signing_secret: str = Field(
        description="Verifies X-Harmoni-Signature. It is not shown again, so store it now"
    )


class WebhookDeliveryResponse(_BaseResponse):
    id: UUID
    webhook_id: UUID
    event_type: str
    status: str = Field(description="pending | retrying | success | failed")
    http_status: int | None = None
    attempt_count: int
    last_attempt_at: datetime | None = None
    delivered_at: datetime | None = None
    error_detail: str | None = None
    created_at: datetime


# ---------------------------------------------------------------------------
# CRM connections
# ---------------------------------------------------------------------------


class ConnectRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=1, max_length=2048)


class ImportProgressResponse(_BaseResponse):
    object_type: str
    status: str = Field(description="RUNNING | DONE | FAILED")
    records: int
    error: str | None = None
    updated_at: datetime


class ConnectionResponse(_BaseResponse):
    provider: str
    status: str = Field(description="NOT_CONNECTED | ACTIVE | NEEDS_RECONNECT | DISCONNECTED")
    external_id: str | None = None
    last_synced_at: datetime | None = None
    last_sync_error: str | None = None
    progress: list[ImportProgressResponse]


# ---------------------------------------------------------------------------
# Messages to other systems
# ---------------------------------------------------------------------------


class SlackStatusResponse(_BaseResponse):
    status: str = Field(description="NOT_CONNECTED | ACTIVE | NEEDS_RECONNECT | DISCONNECTED")
    team_name: str | None = None


class IntegrationSettingsRequest(BaseModel):
    slack_channel: str | None = Field(None, pattern=r"^[CG][A-Z0-9]{6,20}$", description="Id")
    slack_alerts: bool = False
    slack_summary: bool = False
    summary_user_ids: list[UUID] = Field(default_factory=list, max_length=50)
    hubspot_tasks: bool = False
    hubspot_state: bool = False

    @model_validator(mode="after")
    def _channel_is_set(self) -> Self:
        if (self.slack_alerts or self.slack_summary) and not self.slack_channel:
            raise ValueError("slack_channel is required for Slack messages")
        return self


class IntegrationSettingsResponse(IntegrationSettingsRequest, _BaseResponse):
    hubspot_can_write_tasks: bool = Field(description="HubSpot granted the permission")
    hubspot_can_write_state: bool = Field(description="HubSpot granted the permissions")
    email_configured: bool
    failed_deliveries: int = Field(description="In the last 7 days")
    last_error: str | None = None


class AgentRequestResponse(_BaseResponse):
    client_name: str = Field(description="As the agent describes itself. Not verified")
    redirect_host: str = Field(description="Where the approval is sent")
    permissions: list[str]


class AgentApprovalRequest(BaseModel):
    request: str = Field(min_length=1, max_length=8192)
    approve: bool
    channels: list[Channel] = Field(default_factory=lambda: [Channel.EMAIL], min_length=1)
    daily_limit: int | None = Field(50, ge=1, le=10_000)


class RedirectResponse(_BaseResponse):
    redirect_url: str


# ---------------------------------------------------------------------------
# Controlled comparison and Value Ledger
# ---------------------------------------------------------------------------


class ExperimentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    control_share: float = Field(0.5, ge=0.1, le=0.5)


class ExperimentResponse(_BaseResponse):
    id: UUID
    name: str
    control_share: float
    created_by: str
    started_at: datetime
    treatment: int
    control: int


class ActionTestRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    rule_action: ActionType
    alternative: ActionType
    measure: Literal["RESPONDED", "MET"] = "RESPONDED"
    effect: float = Field(0.1, ge=0.02, le=0.5)
    horizon: Literal[7, 30] = 30


class MeasureResult(_BaseResponse):
    alternative: float | None
    rules: float | None
    difference: float | None
    low: float | None
    high: float | None


class ActionTestResult(_BaseResponse):
    status: str
    accounts: int
    accounts_with_result: int
    outcome: MeasureResult
    opted_out: MeasureResult
    ended_because: str | None = None


class ActionTestResponse(_BaseResponse):
    id: UUID
    name: str
    rule_action: ActionType
    alternative: ActionType
    measure: str
    horizon: int
    effect: float
    accounts_needed: int
    created_by: str
    started_at: datetime
    ended_at: datetime | None
    result: ActionTestResult


class PriorityItem(_BaseResponse):
    account_domain: str
    account_name: str | None
    action_type: ActionType
    status: str
    reason: str | None
    amount: float | None
    fatigue_score: float | None
    #: Whether the churn risk rests on enough data
    evidence: str | None
    until: datetime
    net_value: float | None
    risk_before: float | None = None
    risk_after: float | None = None
    is_measured: bool | None = None
    hours: float | None = None
    gain: float | None = None
    time_cost: float | None = None
    fatigue_cost: float | None = None


class ActionEffect(_BaseResponse):
    action: str
    reference: str
    outcome: str
    horizon_days: int
    computed_at: datetime
    decisions: int
    accounts: int
    estimate: float | None
    low: float | None
    high: float | None
    problem: str | None


class ActionAssumption(_BaseResponse):
    action_type: ActionType
    hours: float
    risk_reduction: float


class PriorityResponse(_BaseResponse):
    computed_at: datetime
    weekly_hours: float
    hourly_cost: float
    hours_used: float
    contact_harm: float
    items: list[PriorityItem]
    effects: list[ActionEffect]
    assumptions: list[ActionAssumption]


class AssociationGroup(_BaseResponse):
    recommendations: int
    replied: int
    share: float | None = None


class AssociationResponse(_BaseResponse):
    horizon_days: int
    followed: AssociationGroup
    not_followed: AssociationGroup


class ComparisonMetric(_BaseResponse):
    metric: str
    is_primary: bool
    treatment: float
    control: float
    difference: float
    low: float = Field(description="Lower end of the 95% interval of the difference")
    high: float
    is_conclusive: bool


class ComparisonResponse(_BaseResponse):
    name: str
    started_at: datetime
    enforced_at: datetime | None = None
    until: datetime
    min_accounts: int
    treatment: int
    control: int
    contacts_per_week: dict[str, float] | None = None
    metrics: list[ComparisonMetric]


class ValueReportResponse(_BaseResponse):
    period_start: datetime
    period_end: datetime
    is_complete: bool
    activity: dict[str, int]
    association: AssociationResponse
    comparison: ComparisonResponse | None = None


class RecordResponse(_BaseResponse):
    source: str = Field(description="Table of the record")
    id: str
    account_domain: str
    at: datetime
    detail: str | None = None


# ---------------------------------------------------------------------------
# Error envelope
# ---------------------------------------------------------------------------


class ErrorResponse(BaseModel):
    error: str
    code: str
    request_id: str | None = None
    details: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Sign-in and users
# ---------------------------------------------------------------------------

Role = Literal["viewer", "seller", "revops", "admin"]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(_BaseResponse):
    access_token: str
    expires_in: int = Field(description="Seconds")
    tenant_slug: str
    name: str
    role: Role


class PasswordRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)


class IdentityResponse(_BaseResponse):
    tenant_slug: str
    user_id: str | None = None
    name: str
    role: Role


class UserCreateRequest(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    role: Role


class UserUpdateRequest(BaseModel):
    role: Role | None = None
    is_active: bool | None = None


class UserResponse(_BaseResponse):
    id: str
    email: str
    name: str
    role: Role
    is_active: bool
    has_password: bool


class ReviewedPerson(BaseModel):
    id: str
    role: Role


class AccessReviewRequest(BaseModel):
    #: What the reviewer saw. A change in the meantime is refused
    people: list[ReviewedPerson] = Field(max_length=1000)


class PersonToReview(_BaseResponse):
    id: str
    name: str
    email: str
    role: Role
    last_login_at: datetime | None
    created_at: datetime
    findings: list[str]


class PastReview(_BaseResponse):
    created_at: datetime
    reviewed_by: str
    people: int


class AccessReviewResponse(_BaseResponse):
    people: list[PersonToReview]
    history: list[PastReview]
    is_due: bool


class SetupStep(_BaseResponse):
    key: str
    state: Literal["DONE", "RUNNING", "PROBLEM", "OPEN"]
    count: int | None
    total: int | None


class SetupResponse(_BaseResponse):
    steps: list[SetupStep]
    is_complete: bool


class InviteResponse(_BaseResponse):
    invite_token: str = Field(description="One-time token to set a password. Valid for 7 days")


class UserInvitedResponse(UserResponse, InviteResponse):
    pass


# ---------------------------------------------------------------------------
# Playbook
# ---------------------------------------------------------------------------


class PlaybookVersionResponse(_BaseResponse):
    version: int = Field(description="0 is the built-in default")
    settings: Playbook
    note: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None


class PlaybookResponse(PlaybookVersionResponse):
    defaults: Playbook
    limits: dict[str, dict[str, float]]


class PlaybookSaveRequest(BaseModel):
    base_version: int = Field(ge=0, description="Version that the change was made on")
    settings: Playbook
    note: str | None = Field(None, max_length=500)


class PlaybookOutcome(_BaseResponse):
    fatigue_score: float
    fatigue_severity: FatigueSeverity
    churn_risk_level: str | None
    action_type: str


class PlaybookChange(_BaseResponse):
    domain: str
    before: PlaybookOutcome
    after: PlaybookOutcome


class PlaybookPreviewResponse(_BaseResponse):
    accounts: int
    affected: int
    role_weights_changed: bool = Field(
        description="True if intent scores would also change, which the preview does not show"
    )
    examples: list[PlaybookChange]


# ---------------------------------------------------------------------------
# Responses to actions
# ---------------------------------------------------------------------------


class ActionEventRequest(BaseModel):
    event_type: Literal["SHOWN", "ACCEPTED", "CHANGED", "REJECTED", "EXECUTED"]
    reason: str | None = Field(None, description=f"For REJECTED: {' | '.join(REJECTION_REASONS)}")
    changed_to: ActionType | None = Field(None, description="For CHANGED")

    @model_validator(mode="after")
    def _details_match(self) -> Self:
        if (self.event_type == "REJECTED") != (self.reason is not None):
            raise ValueError("reason is required for REJECTED and not allowed otherwise")
        if self.reason is not None and self.reason not in REJECTION_REASONS:
            raise ValueError(f"reason must be one of {', '.join(REJECTION_REASONS)}")
        if (self.event_type == "CHANGED") != (self.changed_to is not None):
            raise ValueError("changed_to is required for CHANGED and not allowed otherwise")
        return self


class ActionEventResponse(_BaseResponse):
    event_type: str
    reason: str | None = None
    changed_to: str | None = None
    actor: str
    created_at: datetime


class OutcomeResponse(_BaseResponse):
    horizon_days: int
    replied: bool
    met: bool
    stage_changed: bool
    opted_out: bool
    won: bool
    lost: bool


class AgentDecision(_BaseResponse):
    kind: str
    version: int
    decision: str
    reason: str | None
    actor: str
    created_at: datetime


class ActionTraceResponse(_BaseResponse):
    id: UUID
    account_domain: str
    action_type: str
    rationale: str
    created_at: datetime
    expires_at: datetime
    superseded_by: UUID | None = None
    playbook_version: int
    # Null for actions from before the decision log
    policy: str | None = None
    rule_id: str | None = None
    inputs: dict[str, Any] | None = None
    eligible_actions: list[str] | None = None
    selection_probability: float | None = None
    events: list[ActionEventResponse]
    outcomes: list[OutcomeResponse]
    agent_decisions: list[AgentDecision] = Field(
        description="Decisions about what agents proposed for this action"
    )


# ---------------------------------------------------------------------------
# Coordination Gap Report
# ---------------------------------------------------------------------------


class GapCoverage(_BaseResponse):
    contacts: int
    accounts_contacted: int
    sender_known: float | None = Field(description="Share of contacts with a known sender")
    person_known: float | None
    first_contact: datetime | None
    last_contact: datetime | None
    systems: list[str]
    channels: list[str]


class OverlapExample(_BaseResponse):
    domain: str
    week: datetime
    senders: int
    people: int
    contacts: int
    recipients: int
    channels: list[str]


class OverlapSection(_BaseResponse):
    accounts: int
    share_of_contacted: float | None
    weeks: int
    examples: list[OverlapExample]


class SingleContactExample(_BaseResponse):
    domain: str
    known: int
    contacts: int
    contacted_role: str | None


class SingleContactSection(_BaseResponse):
    accounts: int
    share_of_contacted: float | None
    examples: list[SingleContactExample]


class DealVolume(_BaseResponse):
    deals: int
    median_contacts_per_week: float | None = Field(description="Null for fewer than 5 deals")


class VolumeSection(_BaseResponse):
    progressed: DealVolume
    lost_or_quiet: DealVolume


class NoFollowUpExample(_BaseResponse):
    domain: str
    signal_at: datetime
    source: str
    role: str | None


class NoFollowUpSection(_BaseResponse):
    accounts: int
    examples: list[NoFollowUpExample]


class GapReportResponse(_BaseResponse):
    period_start: datetime
    period_end: datetime
    accounts: int
    coverage: GapCoverage
    overlaps: OverlapSection
    single_contact: SingleContactSection
    contact_volume: VolumeSection
    no_follow_up: NoFollowUpSection


class BenchmarkResponse(_BaseResponse):
    segment: str
    similar_accounts: int
    contacts_30d: int
    median_contacts_30d: float
    people_contacted_30d: int
    median_people_contacted_30d: float
    busier_than: float


# ---------------------------------------------------------------------------
# Outreach Governor
# ---------------------------------------------------------------------------


class GovernorCheckRequest(BaseModel):
    account: str = Field(max_length=255, description="Company domain")
    channel: Channel
    purpose: Purpose
    recipient: EmailStr | None = Field(
        None, description="Email of the person. Needed to respect opt-outs. Not stored"
    )
    role: str | None = Field(None, max_length=200, description="Job title, if there is no email")


class GovernorReserveRequest(GovernorCheckRequest):
    idempotency_key: str = Field(min_length=1, max_length=200)
    hold_minutes: int = Field(15, ge=1, le=1440)


class GovernorOverrideRequest(GovernorCheckRequest):
    reason: Literal[
        "CUSTOMER_ASKED", "AGREED_MEETING", "DEAL_DEADLINE", "WRONG_DATA", "SERVICE_UNAVAILABLE"
    ]
    contacted_at: AwareDatetime | None = Field(
        None, description="If the contact already happened while the service was unavailable"
    )
    idempotency_key: str | None = Field(None, min_length=1, max_length=200)


class GovernorAnswer(_BaseResponse):
    id: UUID
    decision: Decision = Field(description="What the sender must do")
    evaluated: Decision = Field(description="Result of the rules before the mode is applied")
    mode: Mode
    rule_id: str
    reason: str
    retry_at: datetime | None
    account_domain: str
    recipient_known: bool = Field(description="If false, opt-outs could not be checked")
    usage: dict[str, float]
    expires_at: datetime | None = Field(None, description="End of the reservation")


class GovernorAccountResponse(_BaseResponse):
    account_domain: str
    mode: Mode
    available: bool
    rule_id: str
    reason: str
    next_available_at: datetime | None
    units_used: float
    units_limit: float
    fatigue_score: float | None
    fatigue_severity: str | None
    action_type: str | None
    action_reason: str | None


class GovernorModeRequest(BaseModel):
    mode: Mode


class SenderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["AUTOMATION", "AGENT", "HUMAN_TOOL"]
    channels: list[Channel] = Field(min_length=1)
    purposes: list[Purpose] = Field(min_length=1)
    daily_limit: int | None = Field(None, ge=1, le=100_000)
    rate_limit_rpm: int = Field(600, ge=1, le=6000)


class SenderUpdate(BaseModel):
    is_active: bool


class SenderResponse(_BaseResponse):
    id: UUID
    name: str
    kind: str
    channels: list[str]
    purposes: list[str]
    daily_limit: int | None
    rate_limit_rpm: int
    is_active: bool
    created_by: str
    created_at: datetime
    requests_7d: int = 0
    within_limits_7d: int = 0
    essential_7d: int = 0
    last_request_at: datetime | None = None


class SenderCredentialResponse(SenderResponse):
    credential: str = Field(description="Shown once")


class GovernorBudget(_BaseResponse):
    account_domain: str
    units_used: float
    units_limit: float
    paused_until: datetime | None


class GovernorReservation(_BaseResponse):
    id: UUID
    account_domain: str
    channel: str
    purpose: str
    sender: str
    created_at: datetime
    expires_at: datetime


class GovernorLogEntry(_BaseResponse):
    id: UUID
    created_at: datetime
    sender: str
    account_domain: str
    channel: str
    purpose: str
    rule_id: str
    reason: str
    evaluated: Decision
    decision: Decision
    retry_at: datetime | None
    override_reason: str | None


class BypassGroup(_BaseResponse):
    sender_system: str
    sender_type: str
    contacts: int
    accounts: int


class BypassExample(_BaseResponse):
    account_domain: str
    channel: str
    sender_system: str
    sender_type: str
    occurred_at: datetime
    role: str | None


class BypassSection(_BaseResponse):
    total: int
    contacts: int
    by_sender: list[BypassGroup]
    examples: list[BypassExample]


class GovernorOverviewResponse(_BaseResponse):
    mode: Mode
    since: datetime
    requests: int
    within_limits: int
    delayed: int
    denied: int
    overrides: int
    essential: int
    budgets: list[GovernorBudget]
    upcoming: list[GovernorReservation]
    conflicts: list[GovernorLogEntry]
    override_list: list[GovernorLogEntry]
    bypasses: BypassSection


class AgentSettingsRequest(BaseModel):
    """The switch and the budget for agent workflows."""

    is_enabled: bool
    monthly_budget_usd: Decimal = Field(ge=0, le=10_000, decimal_places=2)
    levels: dict[Kind, int] = Field(default_factory=dict, description="Only the ones to change")
    auto_deal_review: bool = False


class WorkflowFeedback(_BaseResponse):
    workflow: str
    useful: int
    not_useful: int


class AgentSettingsResponse(_BaseResponse):
    is_enabled: bool
    monthly_budget_usd: float
    spent_usd: float
    completed: int = Field(description="Account briefs this month")
    average_cost_usd: float | None = Field(description="Per account brief")
    levels: dict[str, int]
    max_levels: dict[str, int]
    auto_deal_review: bool
    feedback: list[WorkflowFeedback]


class AgentFeedbackRequest(BaseModel):
    """Whether a result helped."""

    is_useful: bool
    reason: Literal["WRONG", "NOTHING_NEW", "MISSING", "UNCLEAR"] | None = None


class BriefClaim(_BaseResponse):
    text: str
    evidence: list[str]


class BriefContent(_BaseResponse):
    status: str
    changes: list[BriefClaim]
    importance: list[BriefClaim]
    questions: list[str]


class BriefEvidence(_BaseResponse):
    id: str
    text: str
    at: str
    source: str
    source_ids: list[str]


class BriefResponse(_BaseResponse):
    """The latest finished brief, and the state of a newer request."""

    is_enabled: bool
    state: str | None
    error_code: str | None
    run_id: UUID | None
    created_at: datetime | None
    cost_usd: float | None
    model: str | None
    brief: BriefContent | None
    evidence: list[BriefEvidence]
    has_newer_activity: bool
    my_feedback: bool | None


class AccountWorkflow(str, Enum):
    """A workflow of one account, as it is written in an address."""

    DEAL_REVIEW = "deal-review"
    COMMITTEE_COVERAGE = "committee-coverage"
    RE_ENGAGEMENT = "re-engagement"
    CONSENSUS_KIT = "consensus-kit"

    @property
    def workflow(self) -> str:
        """The name in agents.workflows."""
        return self.name


class WorkflowRequest(BaseModel):
    member_id: UUID | None = Field(None, description="Recipient of a draft. Empty: chosen by rules")


class WorkflowResponse(_BaseResponse):
    """The latest finished result, and the state of a newer request."""

    is_enabled: bool
    state: str | None
    error_code: str | None
    run_id: UUID | None
    created_at: datetime | None
    cost_usd: float | None
    model: str | None
    output: dict[str, Any] | None
    evidence: list[BriefEvidence]
    has_newer_activity: bool
    my_feedback: bool | None
    conclusion: dict[str, Any] | None = Field(description="Of a deal review meeting")


class ProposalResponse(_BaseResponse):
    """Something that an agent proposes and a person decides."""

    id: UUID
    run_id: UUID
    workflow: str
    account_domain: str | None
    action_id: UUID | None
    kind: str
    content: dict[str, Any]
    content_hash: str = Field(description="Send it back to approve exactly this content")
    version: int
    editable: list[str]
    edited_by: str | None
    state: str
    result: dict[str, Any]
    is_mine: bool = Field(description="The caller approved this email and can mark it as sent")
    evidence: list[BriefEvidence]
    created_at: datetime
    expires_at: datetime
    decision: str | None
    reason: str | None
    decided_by: str | None
    decided_at: datetime | None


class ProposalHash(BaseModel):
    content_hash: str = Field(min_length=64, max_length=64)


class ProposalEdit(ProposalHash):
    changes: dict[str, Any] = Field(min_length=1)


class ProposalRejection(ProposalHash):
    reason: Literal["WRONG_TIMING", "ALREADY_DONE", "MISSING_CONTEXT", "WRONG_DATA", "DISAGREE"]


class ApprovalResponse(_BaseResponse):
    state: str
    decided_at: datetime
    send_before: datetime | None = Field(None, description="For an email. Then the approval ends")
    warning: str | None = None


class ConclusionRequest(BaseModel):
    """What a deal review meeting decided."""

    decision: Literal["CONTINUE", "CHANGE_APPROACH", "PAUSE", "CLOSE_LOST"]
    cause: Cause
    loss_reason: (
        Literal[
            "NO_BUDGET",
            "COMPETITOR",
            "NO_DECISION",
            "SPONSOR_LEFT",
            "TIMING",
            "PRODUCT_FIT",
            "TOO_MUCH_CONTACT",
            "OTHER",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def _reason_only_for_a_loss(self) -> ConclusionRequest:
        if (self.decision == "CLOSE_LOST") != (self.loss_reason is not None):
            raise ValueError("loss_reason is needed for CLOSE_LOST, and only then")
        return self


class ContentRequest(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    body: str = Field(min_length=20, max_length=4000)
    departments: list[
        Literal[
            "finance",
            "technology",
            "procurement",
            "legal",
            "marketing",
            "sales",
            "operations",
            "people",
            "product",
        ]
    ] = Field(default_factory=list, description="Empty: for everyone")


class ContentResponse(_BaseResponse):
    id: UUID
    title: str
    body: str
    departments: list[str]
    created_by: str
    created_at: datetime
