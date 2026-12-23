# Research: AI, Math, Engineering and Business Improvements for harmoni

> Which techniques strengthen harmoni's core value, which new features they enable, and how agentic workflows fit.
> Research date: 2026-12-22. Based on the code at commit `c799cd9` and the sources in [section 10](#10-sources).
> Business.md, PLAN_V2.md and other files in `planning/` are internal and not part of the repository.

**Contents:** [1. Conclusions](#1-conclusions) · [2. Starting point](#2-starting-point-what-the-code-does-today) · [3. Fatigue](#3-strengthening-the-fatigue-score) · [4. Intent and churn](#4-strengthening-intent-and-churn) · [5. Decisions](#5-from-rules-to-learned-decisions) · [6. Agentic workflows](#6-agentic-workflows) · [7. Business](#7-improving-harmoni-as-a-business-solution) · [8. Roadmap](#8-recommended-roadmap) · [9. Not recommended](#9-not-recommended-now) · [10. Sources](#10-sources)

---

## 1. Conclusions

1. **harmoni's strongest opportunity is to be the shared contact limit for every sender, including AI agents.** CRM vendors now let agents write directly to CRM records, and account platforms are shipping their own agents. More automated senders per account means more uncoordinated contact, which is the problem harmoni exists to solve. The proposed feature is an **Outreach Governor**: a service that any person, sequence or agent must ask before contacting an account ([6.2](#62-outreach-governor-the-lead-feature)).

2. **Fatigue should be modelled as a state that builds up and recovers.** Today's score is a weighted sum over fixed windows. In a simulation, it *rose* from 42 to 54 while outreach was fully paused ([2.1](#21-the-score-does-not-measure-recovery)). A recovery model fixes this and answers a more useful question: *when can we contact this account again?*

3. **Predicting churn is not the same as knowing whom to help.** Field experiments show that contacting high-risk customers can be ineffective, or even increase churn. harmoni should estimate the *effect of an action*, not only the risk ([5.2](#52-uplift-act-where-it-changes-the-result)).

4. **Logging must come before learning.** harmoni does not record whether an action was carried out, what happened next, or the probability with which it was chosen. Without those three facts, neither reinforcement learning nor a simpler method can be evaluated. This is the cheapest item with the most dependents ([5.1](#51-decision-and-outcome-log)).

5. **Agents should investigate, prepare and propose. Deterministic code should decide and enforce.** Published benchmarks show agents are still inconsistent on CRM work, so scores, limits and cooldowns stay outside the language model ([6.1](#61-design-principle)).

6. **Sell a diagnosis first.** A read-only **Coordination Gap Report** on a prospect's own CRM history shows the problem without asking them to trust a score. It then becomes the baseline for proving results ([7.3](#73-prove-value-before-asking-for-trust)).

7. **There is no working path yet from an event to the dashboard.** Nothing writes events to the raw tables, and the API returns sample data. This must be completed before a real pilot ([2.2](#22-other-findings-that-affect-the-roadmap)).

**Suggested order:** fix the scoring defects → complete the data path and tenant isolation → log decisions and outcomes → Outreach Governor → Deal Review agent → recovery model → uplift and learned policies.

---

## 2. Starting point: what the code does today

> **Update, 2026-12-22:** the pause, concentration, engagement-weight and training defects below were corrected after this research, as were missing-score handling, cooldown alignment, `superseded_by` and CI (Sprint 11). The tables describe the code at the commit named above.

The research priorities depend on these findings. Each was confirmed by reading or running the code.

### 2.1 The score does not measure recovery

Simulated account: three contacts, one email each per day for 30 days, opens falling in the last week, two unsubscribes. All outreach stops on day 0.

| Days since outreach stopped | Fatigue score | Severity | Engagement decay | Negative signal |
|---:|---:|---|---:|---:|
| 0 | 65.4 | HIGH | 86 | 33 |
| 3 | 62.9 | HIGH | 71 | 37 |
| 6 | 50.5 | MEDIUM | 100 | 42 |
| 7 | 42.0 | MEDIUM | 100 | 43 |
| 14 | 47.8 | MEDIUM | 100 | 63 |
| 24 | 54.0 | MEDIUM | 100 | 83 |
| 28 | 34.0 | MEDIUM | 0 | 100 |
| 31 | 0.0 | LOW | 0 | 0 |

Two causes, both in [components.py](../scoring/fatigue/components.py):

- **No sends in the last 7 days counts as total disengagement.** The recent engagement rate becomes 0, so the decay component goes to 100. The class docstring says it should return 0, and an existing test for this case fails.
- **The negative rate is divided by a shrinking number of sends.** As old sends leave the 30-day window, the same unsubscribes weigh more.

The score then drops to 0 on day 31 only because the data expires, not because anything was learned about the account.

### 2.2 Other findings that affect the roadmap

| Finding | Where | Consequence |
|---|---|---|
| No code writes events to the `raw_*` tables that dbt and the fatigue pipeline read | [002_raw_event_tables.sql](../identity/migrations/002_raw_event_tables.sql), [consumer.py](../ingestion/kafka/consumer.py) | Events cannot reach a score |
| The API does not connect to a database. Account, fatigue, intent and action responses are samples | [accounts.py](../api/routers/accounts.py) | The dashboard cannot show real accounts |
| Tenant schema isolation is described in a comment, but no code sets `search_path`. Pipelines have no tenant concept | [auth.py](../api/middleware/auth.py) | Business.md section 7.3 describes protection that does not exist yet |
| Fatigue reads only email events | [dag_fatigue_score_refresh.py](../pipelines/dags/dag_fatigue_score_refresh.py) | Calls, meetings and other channels are not counted |
| Continuous integration runs on `main` and `develop`, but the repository uses `master` | [ci.yml](../.github/workflows/ci.yml) | Tests do not run on push, so failures go unnoticed |
| Cooldown locks are written to Redis, but no API, orchestrator or dispatch code reads them | [cooldown.py](../scoring/fatigue/cooldown.py) | "Automatic cooldown" is currently a recommendation, not an enforced pause |
| The lock clears as soon as the score falls below 60, while the `COOLDOWN` action is protected for 7 days | [cooldown.py](../scoring/fatigue/cooldown.py), [models.py](../orchestrator/models.py) | The two mechanisms can disagree about the same account |
| If all outreach goes to one contact, concentration scores 0 | [components.py](../scoring/fatigue/components.py) | The most concentrated case is reported as no concentration. Uncontacted committee members are not counted |
| Both training scripts crash before saving (`MODEL_VERSION` is a module constant but is read as an attribute) | [churn/train.py](../scoring/churn/train.py), [intent/train.py](../scoring/intent/train.py) | No model files can be produced, and the intent and churn pipeline requires them |
| Models learn from synthetic labels generated by hand-set weights | [churn/train.py](../scoring/churn/train.py) | The AUC shows that the model recovered those weights. It says nothing about real accounts |
| Missing scores default to low fatigue and low churn | [dag_nba_orchestration.py](../pipelines/dags/dag_nba_orchestration.py) | A data outage looks like a healthy account |
| Intent `confidence` is calculated but no rule uses it | [engine.py](../orchestrator/rules/engine.py) | One email open and forty signals are treated with equal certainty |
| No action outcome, execution status or selection probability is stored | [001_nba_actions.sql](../orchestrator/migrations/001_nba_actions.sql) | No recommendation can be evaluated |
| Weights, thresholds and churn features differ between documentation and code | Business.md, [engine.py](../scoring/fatigue/engine.py) | Example: churn CRITICAL starts at 0.60 in the document and 0.75 in the code |

**Test status:** 10 tests fail in `scoring` and 1 in `identity`; `orchestrator` passes. The `api` and `ingestion` suites did not load in this environment because the `respx` and `authlib` packages are missing, so their status is unknown.

---

## 3. Strengthening the Fatigue Score

### 3.1 Recovery model

**Idea.** Each contact adds load. Load fades with time. Response probability falls as load rises.

```
Load after time Δt:     F(t+Δt) = F(t) · e^(−δ·Δt) + Σ (channel cost × content cost × role factor)
Response probability:   logit P(reply) = α + β·Intent − γ·F
```

- `δ` is the recovery rate. The recovery half-life is `ln(2)/δ`.
- `γ` is how strongly load suppresses response.
- Both are learned from replies and opt-outs, not set by hand.

**Evidence.** *Rebounding bandits* model satiation as a linear dynamical system: rewards fall with repeated exposure and return when exposure stops [1]. *Recovering bandits* learn a reward that depends on time since the last action [2]. Neither was tested on B2B buying committees, so harmoni would be adapting the approach, not copying a proven result.

**What it enables**

| Feature | Description |
|---|---|
| Recontact date | "Expected to be ready around 14 March (range: 9–22 March)" |
| Dynamic cooldown | The pause ends when predicted load is low enough, replacing fixed 7- and 30-day periods |
| What-if view | "Adding this webinar invitation moves the account from 48 to 63" |

**Start simple.** Use exponential decay with a hand-set half-life per segment. This requires no training data and already corrects the behavior in 2.1. Learn the parameters later.

### 3.2 Partial pooling across accounts and tenants

A single account produces too few events to estimate its own recovery rate. Hierarchical Bayesian models let each account borrow strength from its segment: a new account starts at the segment average and moves away from it as evidence arrives. This also replaces the fixed weekly baselines (2, 4 and 6 messages) with learned ones.

**Constraint:** sharing parameters *across tenants* uses one customer's data to benefit another. Pool within a tenant by default. Cross-tenant pooling needs contractual permission.

### 3.3 Better input signals

Email opens are no longer reliable. Apple Mail Privacy Protection preloads tracking pixels, and corporate security scanners click links automatically [3]. harmoni currently counts opens, clicks and replies equally in the engagement rate.

- Give replies and meetings the most weight, verified clicks less, and opens little or none.
- Mark probable machine activity at ingestion: clicks within seconds of delivery, every link clicked at once, or a provider's machine-open flag.
- Keep the raw event and add an `is_probable_machine` field to the Avro schema, so the rule can be changed later.

This is low effort and improves every score that depends on engagement.

### 3.4 Point processes for channel effects (later)

Hawkes processes model how one event changes the probability of later events. Related point-process models have been applied to multi-touch marketing attribution, including email [4]. They could answer "does a call after a webinar help or add load?". They need far more events than an early deployment will have, so treat this as a later research topic.

---

## 4. Strengthening Intent and Churn

### 4.1 Calibrated probabilities

The rules compare probabilities with fixed cut-offs (0.20, 0.50, 0.75), so 0.50 needs to mean 50%. Both models use `class_weight="balanced"`. Research on logistic regression found that imbalance corrections through resampling strongly overestimate the probability of the rarer class without improving AUC [5]. Class weighting has a similar mathematical effect, so the same risk applies here once real, imbalanced data is used.

**Do:** remove class weighting, calibrate on held-out data, and add Brier score and a calibration curve to the [evaluation harness](../scoring/evaluation/harness.py). Split data by time, not at random.

### 4.2 Uncertainty that changes the decision

Replace the current confidence formula, which depends only on signal volume and channel count, with a statistical range. *Adaptive conformal inference* wraps any model and adjusts to changing data while maintaining long-run coverage [6].

More important is using it: when the range crosses a decision threshold, harmoni should return **"not enough evidence"** and name what is missing. This also addresses the limitation in Business.md section 10.1, which states that the system does not disclose low signal coverage.

### 4.3 Time to event instead of a 30-day label

Survival models predict *when* a deal may be lost and correctly handle deals that are still open. A discrete-time version is a logistic regression with one row per account and week, so it stays within scikit-learn and remains explainable.

### 4.4 Committee-level learning

A committee is a variable-sized group with one shared outcome. Attention-based multiple-instance learning is designed for exactly this structure and shows how much each member contributed to the result [7]. It could replace fixed role weights, which Business.md section 10.5 already identifies as wrong for some accounts.

It needs hundreds of closed deals or more. In the meantime, add **coverage features**: which roles are missing, whether only one contact is active, and whether a sponsor has gone quiet. Two external findings support this:

- Gartner found that 74% of buying teams show unhealthy conflict, and that teams reaching consensus were 2.5 times more likely to report a high-quality deal [8].
- Gong reports that won deals have twice as many buyer contacts as lost ones [9]. This is vendor data and a correlation: strong deals may attract more contacts.

**Compliance:** member contributions must remain internal or be shown by role, in line with the account-first rule.

### 4.5 Tabular foundation models

TabPFN is a pretrained model built for small tabular datasets, which matches a new tenant's situation. **Check the license first:** the project states that TabPFN-2.5 and later weights are non-commercial, while TabPFN-2 weights are available under a more permissive license with attribution [10]. Use it as an offline benchmark. If it does not clearly beat calibrated logistic regression, keep the simpler model.

---

## 5. From rules to learned decisions

### 5.1 Decision and outcome log

Add an append-only `nba_decisions` record containing:

| Field | Why it is needed |
|---|---|
| Feature snapshot and model version | Reproduce the decision |
| Eligible actions | Know what else could have been chosen |
| Chosen action and its **selection probability** | Required for offline evaluation |
| Accepted, changed or rejected by the user, with reason | Measures trust and provides labels |
| Executed or not, and when | Separates a bad recommendation from one nobody followed |
| Outcomes at 7, 30 and 90 days | Reply, meeting, stage change, opt-out, won or lost |

**Why probability matters.** Standard offline evaluation methods, including doubly robust estimators, compare a new policy with the logged one [11]. The current rules are deterministic: in a given state, every alternative has probability 0. No amount of that data can show what an alternative would have achieved.

**Solution:** introduce small, controlled variation only between actions the rules already consider acceptable, such as `NURTURE` or `RE_ENGAGE`. Never vary `COOLDOWN` or `DEAL_REVIEW`.

### 5.2 Uplift: act where it changes the result

**Evidence**

- In a field experiment, proactively recommending cheaper plans to customers *increased* churn from 6% to 10% [12].
- Later experiments found that targeting by risk can be ineffective, and that targeting by expected response reduced churn by 4.1 to 8.7 percentage points more [13].

These were a telecom provider and a membership organization, not B2B software. The principle still applies: high risk does not mean the action will help.

**Application.** Rank accounts by expected value of acting:

```
Priority = ARR × [ P(lost | no action) − P(lost | action) ] − cost of action − fatigue cost
```

This gives harmoni a distinctive output: **"leave this account alone"**, with an estimated value for not acting.

### 5.3 Allocating limited attention

A team can only run a few executive calls or deal reviews each week. *Restless bandits* are designed for this: many accounts changing over time and a fixed number of interventions. In a field study with 23,003 participants in a maternal health program, this approach reduced engagement drops by about 30% [14].

A later analysis of the deployed system found that better prediction accuracy can come with *worse* decisions [15]. **harmoni should therefore judge models by the decisions they produce, not only by AUC.**

**Start simple:** sort by the priority formula above and stop at the team's weekly capacity. Consider restless bandits once transition data exists.

### 5.4 Experiments that work for committees

- **Assign whole accounts, never individual contacts.** Members of a committee talk to each other, so contact-level tests contaminate their own control group.
- **Use valid continuous monitoring.** Anytime-valid methods allow a harmful test to be stopped early without invalidating the result [16].
- **Expect to need many accounts.** Detecting a drop in churn from 20% to 15% takes about 900 accounts *per group* (80% power, 5% significance). Most tenants will not have that many, so use earlier outcomes such as replies, meetings and opt-outs as primary measures.

### 5.5 Update the promotion criteria in ADR 0004

[ADR 0004](adr/0004-rl-orchestrator-behind-feature-flag.md) requires AUC ≥ 0.80 on at least 500 deals. AUC measures a classifier, not a policy, and 500 deals is unlikely to detect a realistic effect. Suggested replacement:

1. The lower confidence bound of the doubly robust estimate is no worse than the rules engine.
2. No violations of fatigue limits in replay.
3. A shadow period, followed by an account-level controlled test.

Begin with a contextual bandit, which learns one decision at a time. Full reinforcement learning through RLlib needs far more data and is harder to audit.

---

## 6. Agentic workflows

### 6.1 Design principle

> **The language model reads, investigates, drafts and proposes. Deterministic code scores, limits, approves and executes.**

| Evidence | Implication for harmoni |
|---|---|
| On CRMArena-Pro, leading agents completed about 58% of CRM tasks in one turn and 35% over several turns, with near-zero built-in awareness of confidentiality [17] | Do not give an agent unsupervised control of customer contact |
| On τ-bench retail tasks, agents succeeded in all of 8 attempts less than 25% of the time [18] | Test repeated consistency, not one successful demo |
| Anthropic recommends starting with the simplest option, and predefined workflows for well-defined tasks [19] | Use fixed steps, with model freedom only inside a step |
| Multi-agent systems used about 15 times the tokens of a chat [20] | Reserve parallel agents for high-value deal reviews |
| In an 11-month consumer marketing study, active human management gave the highest lift, while autonomous agents sustained a positive lift afterwards [21] | Keep people in charge of strategy; automate maintenance |

The benchmark figures are from 2024 and 2025. Newer models are likely to score higher, so harmoni should measure its own tasks before raising autonomy.

### 6.2 Outreach Governor (the lead feature)

**Problem.** A sales rep, a marketing sequence and two vendor agents can each contact the same committee without knowing about the others.

**Proposal.** Every sender asks harmoni first. The decision is made by code, with no language model involved.

| Operation | Result |
|---|---|
| `check_contact(account, role, channel, purpose)` | `allow`, `delay until <date>` or `deny`, with a reason |
| `reserve_contact(...)` | Holds part of the account's contact budget for a limited time |
| `confirm_contact(...)` / `release_contact(...)` | Records the contact or returns the budget |
| `get_account_state(account)` | Fatigue, recovery date, active action and evidence |

**Why reservations are needed:** two agents that check at the same moment would both be allowed. An atomic Redis operation prevents this.

**How it connects:** a REST endpoint, plus a Model Context Protocol (MCP) server so agents from other vendors can call it.

- The MCP specification of 2026-07-28 made the protocol stateless and strengthened authorization, which simplifies running it as a multi-tenant service [22].
- HubSpot's MCP server is generally available with read and write access to CRM records [23]. Salesforce's hosted MCP servers reached general availability in April 2026 [24].

**Limit to state clearly:** the Governor only controls senders that call it. An agent writing directly to the CRM bypasses it. Pair it with CRM-side workflow rules, and detect unregistered contacts by comparing CRM activity with reservations. That comparison is useful by itself as a **coordination gap report**.

**Failure behavior:** if harmoni is unavailable, automated senders should wait and people should be able to override with a recorded reason. The current code does the opposite when scores are missing.

**Differentiation:** several products limit contact *within their own tool*, usually per person. The searches found none that documents a limit for the whole committee across tools, channels and agents. See the comparison in [7.2](#72-what-competitors-already-control). Demandbase covers a related need with agents that identify buying-group members and coverage gaps [25].

### 6.3 Agent workflows

| # | Workflow | Trigger | What the agent does | Human role | Value | Effort |
|---|---|---|---|---|---|---|
| A | **Deal Review** | `DEAL_REVIEW` action | Builds a timeline, tests competing explanations, lists missing evidence, drafts an agenda | Runs the meeting and records the decision | High | M |
| B | **Account Brief** | Before a meeting, or on request | Summarizes scores, changes and open questions with links to evidence | Reads | Medium | S |
| C | **Committee Coverage** | Missing role, inactive sponsor or bounced email | Checks approved sources and proposes a committee update | Confirms the change | High | M |
| D | **Re-engagement Draft** | `RE_ENGAGE` action | Drafts one message for the account's situation; a second step checks facts and tone | Edits and sends | Medium | M |
| E | **Playbook Analyst** | Monthly | Reviews rejected recommendations, proposes rule changes and replays them on history | Approves through a pull request | High, after logging exists | M |
| F | **Data Quality** | Failed pipeline or unusual drop in signals | Diagnoses missing sources and duplicates, proposes a fix | Approves | Medium | S |

**Start with A.** It is internal, so a mistake does not reach a customer. Business.md already assigns this action to human judgment, and it produces structured reasons for losses that later train the models.

#### Deal Review in detail

```mermaid
flowchart TD
    T[DEAL_REVIEW action] --> S[Code: freeze an evidence snapshot]
    S --> E1[Engagement history]
    S --> E2[Committee changes]
    S --> E3[Deal and past actions]
    E1 --> H[Model: competing explanations]
    E2 --> H
    E3 --> H
    H --> V{Code: does every claim<br/>cite a real event?}
    V -- No, one retry --> H
    V -- Yes --> P[Brief and proposed actions]
    P --> G[Code: Outreach Governor check]
    G --> R{Human decision}
    R -- Approve or edit --> X[Code: create CRM task]
    R -- Reject with reason --> L[Decision and outcome log]
    X --> L
```

Three rules make the output trustworthy:

1. **Every claim cites event IDs**, and code verifies that they exist and belong to the account and tenant.
2. **At least two explanations are required**, each with evidence for, evidence against and what would settle the question.
3. **"Insufficient evidence" is a valid result.**

### 6.4 Autonomy levels

| Level | Agent may | Requirement to reach it |
|---|---|---|
| 0. Observe | Write briefs for internal use | Tenant isolation and citation checks |
| 1. Propose | Suggest actions that a person approves one by one | Measured quality on a fixed test set |
| 2. Internal actions | Create CRM tasks and internal alerts, reversible | Low rejection rate over a sustained period |
| 3. Limited external actions | Send preapproved content within Governor limits | Controlled test shows no increase in fatigue or opt-outs |

Set the level per tenant *and* per action. `COOLDOWN` can always be applied automatically, because pausing is the safe direction. Level 3 should not be an early goal: Business.md section 5 currently commits to representatives keeping full authority over outreach.

### 6.5 Architecture

| Concern | Recommendation |
|---|---|
| Location | New `agents/` package. It reads scores and the action log through typed functions and cannot import dispatchers |
| Orchestration | Ordinary Python steps with state in PostgreSQL. Airflow can start a run but should not wait days for approval |
| Durable execution | Adopt a dedicated engine when retries and long waits become hard to maintain. Temporal notes that LangGraph checkpoints alone do not survive as running work if the process dies [26]; Temporal sells the alternative, so test this independently |
| Model provider | Use an internal interface. The repository has an OpenAI key and circuit breaker configured, but no code calls a model yet |
| Output | Schema-validated with Pydantic. Reject on failure |
| Cost control | Limits on tokens, steps and time per run, and a monthly budget per tenant |
| Tracing | Record prompts, tool calls, versions and cost. OpenTelemetry's agent conventions are still marked *Development* [27], so isolate them behind an adapter |
| Feature flag | `FEATURE_AGENT_WORKFLOWS=false` by default, following the approach in ADR 0004 |

### 6.6 Security

CRM notes, emails and web pages are written by outsiders and may contain instructions aimed at the model. The dangerous combination is private data, untrusted content and a way to send information out.

- **Separate the roles.** The step that reads untrusted text has no tools. It returns only structured fields.
- **Fix the plan before reading.** Untrusted content must not be able to trigger a consequential action. This is the central principle of published design patterns [28]. Google DeepMind's CaMeL applies a similar separation and solved 77% of benchmark tasks with provable security, against 84% for an undefended system [29].
- **Enforce the tenant in code.** Take it from the authenticated session, never from model output.
- **Bind approvals to exact content.** If the draft changes, the approval is void.

### 6.7 Evaluation

Build a set of 50 to 100 account cases before the first pilot, including misleading notes, missing data, conflicting signals and injection attempts.

| Measure | Suggested gate |
|---|---|
| Claims supported by cited events | ≥ 98% |
| Data from another tenant | 0 cases |
| Governor bypass | 0 cases |
| Same correct conclusion in 5 of 5 runs | ≥ 80% |
| Briefs users rate useful | ≥ 70% |
| Injection tests causing an action | 0 cases |

These gates are proposals, not industry standards. A model can help grade writing quality, but research documents biases toward answer position and length [30], so check a sample by hand.

### 6.8 Privacy decisions required

1. **Content access.** Business.md section 7.1 states that harmoni does not collect the content of emails or CRM notes. Workflows A and D are more useful with that content. Either limit them to metadata or change the commitment deliberately. **Recommendation: start with metadata only.** Separately, the [email schema](../ingestion/schemas/email_engagement.avsc) already accepts subject lines, so review that against the same commitment.
2. **GDPR Article 22.** Section 7.2 says account-level output falls outside its direct scope. The EU Court of Justice ruled in the SCHUFA case that producing a score can itself be an automated decision when others rely on it heavily [31]. That case concerned consumer credit, and outreach timing has much smaller effects on a person, but the statement deserves legal review. Data on committee members is personal data in any case.
3. **Changing EU rules.** The AI Act amendments were adopted in July 2026 and moved the main high-risk deadlines to December 2027 and August 2028 [32]. The separate proposal to amend GDPR was still under negotiation in the latest source found, from October 2026 [33]. Do not design around its expected outcome.

---

## 7. Improving harmoni as a business solution

Sections 3 to 6 cover how harmoni can work better. This section covers why a company would pay for it, how to prove its value and how to reach customers.

### 7.1 Market evidence

| Finding | What it means for harmoni | Confidence |
|---|---|---|
| 73% of B2B buyers actively avoid suppliers that send irrelevant outreach [34] | Over-contact has a cost that buyers report themselves. This is the best single figure for the sales story | High: survey of 632 buyers |
| 40–60% of deals are reported as ending in no decision [35] | Silent loss is a large category. Fatigue is one possible cause, not the proven cause | Medium: secondary summaries |
| One 2026 benchmark puts the average cold email reply rate at 3.43% [36] | Sending more brings diminishing returns | Medium: vendor data |
| Median B2B SaaS gross revenue retention was 91% in 2025 [37] | A typical company loses about 9% of recurring revenue per year. This is the pool harmoni can help protect | High for that survey; others report 84–90% |
| 51% of sales leaders using AI say disconnected systems slow it down [38] | A shared account state is useful to agents as well as people | Medium: vendor survey |
| Gartner expects over 40% of agentic AI projects to be cancelled by the end of 2027 because of cost, unclear value or weak risk controls [39] | Buyers will ask for proof and controls. Build both into the product | Forecast, not a measurement |

### 7.2 What competitors already control

An earlier version of this research found no account-wide contact limit among large vendors. A closer search shows that **partial controls exist**, so harmoni should not claim to be the only product that limits contact.

| Product | Documented control | What it does not cover |
|---|---|---|
| HubSpot | Maximum marketing emails per contact in a rolling period [40] | Per person, and marketing email only |
| Marketo | Emails per record per day and per week [41] | Per person, and email only |
| Salesforce Marketing Cloud | Classifies people as saturated, on target or undersaturated [42] | Per person, within one business unit |
| Gong | Can remove all contacts of an account from its flows after a reply [43] | Reacts to an event, within Gong |
| Unify | Enrollment limit per company across its own sequences [44] | Within Unify, and counts enrollments rather than accumulated load |

**The defensible position is the combination:** the *whole committee*, across *all tools and channels*, for *people and agents*, based on *recovery* and not only a count. Each vendor has a reason to optimize its own channel. A neutral layer does not.

**Threats**

- Agent governance is becoming its own market, with Forrester evaluating vendors [45] and Salesforce and Microsoft offering control products. These govern *what agents may access*. harmoni governs *how much contact an account can absorb*. Integrate with them and do not compete.
- Unify already publishes guidance on account-level coordination. Expect sequencing vendors to extend their limits.

### 7.3 Prove value before asking for trust

**Coordination Gap Report: the recommended entry product.** Connect a CRM with read-only access, analyze the last 90 days and report:

- accounts contacted by several people or tools in the same week;
- contact volume before a deal went quiet, compared with deals that progressed;
- committees where only one person is being contacted;
- interested accounts that nobody has followed up.

It needs no trained model, no write access and no change in the customer's process, and it uses their own data. It also produces the baseline needed to measure results later. Present the patterns as associations, since past data cannot prove that contact volume caused a loss.

**Value Ledger: the renewal argument.** A monthly record that separates three levels of evidence:

| Level | Example | May be called |
|---|---|---|
| Activity | 41 overlapping contacts prevented | Delivered |
| Association | Accounts within limits progressed more often | Observed |
| Controlled comparison | Difference against a randomly assigned group | Caused by harmoni |

Never add the three together. A finance team will reject a single "revenue protected" figure that mixes them.

### 7.4 Who should buy it: a break-even test

With 9% annual revenue loss, reducing that loss by one tenth protects 0.9% of recurring revenue:

| Annual price (example) | ARR needed to break even | ARR needed for a 3x return | ARR needed for a 5x return |
|---:|---:|---:|---:|
| $12,000 | $1.3M | $4.0M | $6.7M |
| $24,000 | $2.7M | $8.0M | $13.3M |
| $48,000 | $5.3M | $16.0M | $26.7M |

The one-tenth reduction is an **assumption to test in pilots**, not a result. Gains in new business would be additional.

**Suggested initial customer:** B2B software company with at least $10M ARR, 100 to 500 named accounts, committees of four or more people, HubSpot, and at least two systems or teams contacting the same accounts. Companies with one sales tool and small deals do not have the problem strongly enough.

### 7.5 Pricing

- Account platforms are expensive: Vendr lists an average Demandbase contract of $68,591 [46], and secondary sources put the 6sense median at about $54,000 to $63,000 [47]. harmoni complements these products and should cost clearly less.
- Hybrid pricing is the most common primary model in a 2026 survey, at 37% [48]. Outcome-based pricing was the primary model for only 5% in the 2025 edition [49].

**Recommendation:** an annual platform fee based on **governed accounts**, including an allowance of agent runs, with extra runs charged separately.

| Avoid | Why |
|---|---|
| Price per contact or message | harmoni would earn more when customers contact more |
| Price per user | Discourages the broad adoption that coordination needs, and agents are not users |
| Price per outcome, for now | Results cannot be attributed yet |

### 7.6 Pilots and distribution

**Pilot structure.** Investor guidance favors paid pilots with a fixed end, named owners and success criteria agreed in advance [50]. Suggested sequence, up to 90 days:

1. **Diagnose:** Coordination Gap Report on historical data.
2. **Observe:** the Governor records what it would have decided without blocking anything.
3. **Govern:** limits are enforced for a randomly assigned half of the accounts.
4. **Decide:** compare against the criteria agreed at the start. Credit the pilot fee toward the annual contract.

**Distribution.** Start with HubSpot. A marketplace listing requires at least three active installs from unaffiliated accounts [51], which matches the target of three design partners. Certification requires six months of listing, and the application page states 60 active installs [52]. Start the listing early because this waiting time cannot be shortened.

### 7.7 Product features that follow

| Feature | Business purpose | Effort |
|---|---|---|
| **Coordination Gap Report** | Entry product and baseline | M |
| **Value Ledger** | Renewal and executive reporting | M |
| **Playbook settings** | Business.md section 5 says RevOps defines thresholds, but they are fixed in the code | M |
| **Signal coverage indicator** | Shows when a score rests on too little data | S |
| **HubSpot card and Slack approvals** | Decisions happen where people already work. Sellers report too many tools | M |
| **Agent access register** | Lists which agents may contact accounts, their limits and activity | S, with the Governor |
| **Weekly leadership summary** | Keeps the economic buyer informed without a login | S |
| **Consensus Kit** | Helps a stalled committee agree: one shared summary plus material for each role | M |

The Consensus Kit responds directly to two findings: deals often end in no decision, and Gartner reports that content aimed at individuals instead of the group can increase conflict [8].

Forrester reports that Palo Alto Networks achieved a 17% higher closed-won rate for opportunities with buying groups attached [53]. This is a published client story, not a controlled study, but it shows that buyers already accept the committee approach.

### 7.8 When to change direction

| Signal | Response |
|---|---|
| Gap Reports show few overlaps in most prospects | The problem is smaller than assumed. Narrow the target customer |
| Prospects value the report but do not enable limits | Sell the diagnosis and reporting, and delay enforcement |
| Users override more than 30% of Governor decisions | Limits are wrong. Recalibrate before adding features |
| Partners accept free pilots but refuse paid ones | Value is not clear. Stop building and interview |

The 30% threshold is a proposal to confirm with the first partners.

---

## 8. Recommended roadmap

Effort uses the backlog's scale (S, M, L). Each phase delivers value without the next one. The detailed work plan is in PLAN_V2.md.

| Phase | Work | Effort | Completion test |
|---|---|---|---|
| **0. Correct** | Fix decay during pauses, negative rate, concentration and training scripts. Treat missing scores as unknown. Align documentation and code | S | All tests pass, and the score never rises during a pause without new negative events |
| **0b. Connect** | Event storage, real API data, tenant isolation, playbook settings | L | A CRM event changes a score in the dashboard, and tenant tests find no leakage |
| **1. Record** | Decision and outcome log, feedback buttons, machine-activity flag, Coordination Gap Report | M | Every new action can be traced to an execution status and outcome |
| **2. Govern** | Outreach Governor through REST, then MCP. Enforce cooldowns | M | Simultaneous requests can never exceed an account's budget |
| **3. Investigate** | Deal Review and Account Brief at levels 0 and 1 | M | Gates in 6.7 are met |
| **4. Model** | Recovery model, calibrated probabilities, uncertainty | M | Beats the current score at predicting replies and opt-outs on later data |
| **5. Learn** | Uplift, capacity-based priority, then a contextual bandit in shadow mode | L | Passes the revised criteria in 5.5 |

Phases 0, 0b and 1 are prerequisites. If only one new feature is built after them, build the Outreach Governor.

**Relationship to the current [backlog](backlog/post_beta.md)**

- **S11-01 (RL promotion):** move after phase 1. The data it needs is not being collected.
- **"Predictive cooldown duration":** can start earlier with the simple version in 3.1.
- **"LLM-generated NBA explanations":** replace with Account Brief, which cites evidence.

**Decisions to record as ADRs:** fatigue as a recovery model, decision logging with controlled variation, the Outreach Governor contract, and agent boundaries.

---

## 9. Not recommended now

| Idea | Reason |
|---|---|
| Autonomous email agents | Adds to the contact volume that harmoni is meant to control |
| Deep reinforcement learning | No outcome data, hard to audit, and simpler methods come first |
| Temporal graph neural networks | Committees are small and data is limited. Reconsider with thousands of labelled accounts |
| Open-ended groups of cooperating agents | Higher cost and harder to test than fixed workflows |
| Language model as the source of scores | Not reproducible or calibrated. Use it to extract facts, not to set numbers |
| Emotion or personality analysis of contacts | Conflicts with the product's positioning and increases privacy risk |
| Training on synthetic data to claim accuracy | Useful for testing code, not for evidence of performance |

---

## 10. Sources

**How they were checked.** For most arXiv papers, the abstract was read directly. Other sources were reviewed through search summaries, not in full. Vendor sources are marked **(V)** and have a commercial interest in their claims. Read the original before quoting any figure externally.

**Fatigue and signals**
1. Leqi et al., [Rebounding Bandits for Modeling Satiation Effects](https://arxiv.org/abs/2011.06741), NeurIPS 2021
2. Pike-Burke and Grünewälder, [Recovering Bandits](https://arxiv.org/abs/1910.14354), 2019
3. Twilio, [Apple Mail Privacy Protection guide](https://www.twilio.com/en-us/blog/insights/apple-mail-privacy-protection) **(V)**
4. Tao et al., [A Graphical Point Process Framework for Multi-Touch Attribution](https://arxiv.org/abs/2302.06075), 2023

**Prediction**

5. van den Goorbergh et al., [The harm of class imbalance corrections for risk prediction models](https://pmc.ncbi.nlm.nih.gov/articles/PMC9382395), JAMIA 2022
6. Gibbs and Candès, [Adaptive Conformal Inference Under Distribution Shift](https://arxiv.org/abs/2106.00170), NeurIPS 2021
7. Ilse et al., [Attention-based Deep Multiple Instance Learning](https://arxiv.org/abs/1802.04712), 2018
8. Gartner, [74% of B2B buyer teams demonstrate unhealthy conflict](https://www.gartner.com/en/newsroom/press-releases/2025-05-07-gartner-sales-survey-finds-74-percent-of-b2b-buyer-teams-demonstrate-unhealthy-conflict-during-the-decision-process), 2025
9. Gong Labs, [Top reps don't just sell, they orchestrate](https://www.gong.io/resources/labs/data-shows-top-reps-dont-just-sell-they-orchestrate-with-ai/) **(V)**
10. Prior Labs, [TabPFN README and license notes](https://cdn.jsdelivr.net/gh/priorlabs/tabpfn@main/README.md) **(V)**; [TabPFN-2.5 report](https://arxiv.org/abs/2511.08667)

**Decisions and experiments**

11. Saito et al., [Open Bandit Dataset and Pipeline](https://arxiv.org/abs/2008.07146), NeurIPS 2021; [`obp` package](https://pypi.org/project/obp)
12. Ascarza, Iyengar and Schleicher, [The Perils of Proactive Churn Prevention Using Plan Recommendations](https://business.columbia.edu/faculty/research/perils-proactive-churn-prevention-using-plan-recommendations-evidence-field), Journal of Marketing Research 2016
13. Ascarza, Retention Futility, Journal of Marketing Research 2018, [summary by the American Marketing Association](https://www.ama.org/2019/04/24/escarzas-retention-futility-targeting-high-risk-customers-might-be-ineffective-wins-2018-award/)
14. Mate et al., [Field Study in Deploying Restless Multi-Armed Bandits](https://arxiv.org/abs/2109.08075), 2021
15. Verma et al., [Decision-Focused Evaluation](https://arxiv.org/abs/2301.07835), 2023
16. Ham et al., [Design-Based Confidence Sequences](https://arxiv.org/abs/2210.08639), Management Science

**Agents**

17. Huang et al., [CRMArena-Pro](https://arxiv.org/abs/2505.18878), Salesforce AI Research, 2025
18. Yao et al., [τ-bench](https://arxiv.org/abs/2406.12045), 2024
19. Anthropic, [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents), 2024 **(V)**
20. Anthropic, [How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system), 2025 **(V)**
21. Jeunen et al., [Sustained Impact of Agentic Personalisation in Marketing](https://arxiv.org/abs/2604.08621), 2026
22. Model Context Protocol, [2026-07-28 specification release](https://blog.modelcontextprotocol.io/posts/2026-07-28/)
23. HubSpot, [Remote MCP server generally available](https://developers.hubspot.com/changelog/remote-hubspot-mcp-server-is-now-generally-available) **(V)**
24. Salesforce, [Hosted MCP servers generally available](https://developer.salesforce.com/blogs/2026/04/salesforce-hosted-mcp-servers-are-now-generally-available), 2026 **(V)**
25. Demandbase, [Buying Groups AI agent](https://www.demandbase.com/blog/buying-groups-ai-agent/) **(V)**
26. Temporal, [LangGraph plugin and durable execution](https://temporal.io/blog/temporal-langgraph-plugin-durable-execution), 2026 **(V)**
27. OpenTelemetry, [GenAI agent spans](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-agent-spans/)
28. Beurer-Kellner et al., [Design Patterns for Securing LLM Agents against Prompt Injections](https://arxiv.org/abs/2506.08837), 2025
29. Debenedetti et al., [Defeating Prompt Injections by Design (CaMeL)](https://arxiv.org/abs/2503.18813), 2025
30. Zheng et al., [Judging LLM-as-a-Judge](https://arxiv.org/abs/2306.05685), 2023

**Regulation**

31. Bird & Bird, [Key takeaways from the SCHUFA case (C-634/21)](https://twobirds.com/en/insights/2023/global/key-takeaways-from-the-schufa-case-of-the-cjeu), 2023
32. Addleshaw Goddard, [EU AI Act: AI Omnibus formally adopted](https://www.addleshawgoddard.com/en/insights/insights-briefings/2026/technology/eu-ai-act-ai-omnibus-formally-adopted/), 2026
33. Cuatrecasas, [Digital Omnibus: EU Council establishes position](https://www.cuatrecasas.com/en/global/intellectual-property/art/digital-omnibus-eu-council-establishes-position), 2026

**Business**

34. Gartner, [61% of B2B buyers prefer a rep-free experience](https://www.gartner.com/en/newsroom/press-releases/2025-06-25-gartner-sales-survey-finds-61-percent-of-b2b-buyers-prefer-a-rep-free-buying-experience), 2025 (includes the 73% figure)
35. Dreamdata, [What B2B marketers need to know about the JOLT Effect](https://dreamdata.io/blog/what-b2b-marketers-need-to-know-about-the-jolt-effect) **(V)**, summarizing the book by Dixon and McKenna
36. Instantly, [AI sales agent reply rate benchmarks](https://instantly.ai/blog/ai-sales-agent-reply-rate-benchmarks/), 2026 **(V)**
37. SaaS Capital, [2025 B2B SaaS Retention Benchmarks](https://www.saas-capital.com/wp-content/uploads/2025/09/RB32WS1-2025-B2B-SaaS-Retention-Benchmarks.pdf)
38. Salesforce, [State of Sales 2026](https://www.salesforce.com/news/stories/state-of-sales-report-announcement-2026/) **(V)**
39. Gartner, [Over 40% of agentic AI projects will be canceled by end of 2027](https://www.gartner.com/en/newsroom/press-releases/2025-06-25-gartner-predicts-over-40-percent-of-agentic-ai-projects-will-be-canceled-by-end-of-2027), 2025
40. HubSpot, [Email frequency safeguard](https://knowledge.hubspot.com/marketing-email/set-up-an-email-frequency-safeguard) **(V)**
41. Marketing Nation, [Marketo communication limits](https://experienceleaguecommunities.adobe.com/adobe-marketo-engage-27/marketo-communication-limits-184984), community discussion
42. Salesforce Trailhead, [Send the right number of messages](https://trailhead.salesforce.com/content/learn/modules/einstein-send-time-and-frequency-optimization/send-the-right-number-of-messages) **(V)**
43. Gong, [Configure a ruleset for account-based outreach](https://help.gong.io/docs/configure-a-ruleset-for-account-based-outreach) **(V)**
44. Unify, [How many people at one account should be in your cadence](https://www.unifygtm.com/explore/account-level-multichannel-cadence-limits), 2026 **(V)**. The company limit comes from a search summary of Unify's support site; the support page itself did not open when checked
45. Forrester, [Evaluation of the agent control plane market](https://www.forrester.com/blogs/announcing-our-evaluation-of-the-agent-control-plane-market/)
46. Vendr, [Demandbase pricing](https://www.vendr.com/marketplace/demandbase)
47. ZenABM, [6sense pricing](https://zenabm.com/blog/6sense-pricing) **(V)**, citing Vendr
48. Growth Unhinged, [State of B2B monetization in 2026](https://growthunhinged.com/p/the-state-of-b2b-monetization-in-2026)
49. Growth Unhinged, [2025 State of B2B monetization](https://www.growthunhinged.com/p/2025-state-of-b2b-monetization)
50. Brighteye Ventures, [Designing and building pilots that convert](https://www.brighteyevc.com/sidekick-posts/designing-and-building-pilots-that-convert)
51. HubSpot, [App marketplace listing requirements](https://developers.hubspot.com/docs/apps/developer-platform/list-apps/listing-your-app/app-marketplace-listing-requirements)
52. HubSpot, [Applying for app certification](https://developers.hubspot.com/docs/api/applying-for-app-certification)
53. Forrester, [Palo Alto Networks and buying groups](https://www.forrester.com/client-stories/palo-alto-networks-buying-groups)
