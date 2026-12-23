# 0004: RL Orchestrator Isolated Behind Feature Flag
**Status**: Accepted
**Date**: 2026-05-17, promotion criteria updated 2026-12-23

## Context

The long-term vision for the Next Best Action (NBA) orchestrator is a reinforcement learning policy that learns optimal outreach sequences from deal outcome feedback. However, at launch:
- No production deal-outcome data exists to train on
- The reward function design is not finalized
- RL policies are harder to audit and explain to enterprise buyers than deterministic rules
- An RL policy that learns to maximize short-term engagement could increase fatigue if miscalibrated

We need to ship a working NBA engine in Sprint 7 without blocking the RL research track.

## Decision

The NBA orchestrator ships in two isolated layers:

**Layer 1 — Deterministic Rules Engine** (production-ready, Sprint 7):
- Explicit decision tree: (FatigueScore × IntentScore × ChurnProbability) → `NextBestAction`
- Fully auditable: every action has a documented rule ID and rationale
- Lives in `orchestrator/rules/`

**Layer 2 — RL Policy** (research-only until offline evaluation passes):
- Lives exclusively in `orchestrator/rl/`
- **Cannot be imported from any production code path** — enforced by a CI import boundary check
- Activated only via the `FEATURE_RL_ORCHESTRATOR=false` environment flag
- The flag defaults to `false` and must be explicitly set to `true` in any non-production environment to run experiments

Activation guard pattern (required in every RL entry point):
```python
import os
if os.getenv("FEATURE_RL_ORCHESTRATOR", "false").lower() != "true":
    raise RuntimeError(
        "RL orchestrator is disabled. Set FEATURE_RL_ORCHESTRATOR=true to enable (non-production only)."
    )
```

### Promotion criteria (updated 2026-12-23)

The first criteria used AUC-ROC on deal outcomes. That measures a prediction, not whether another choice would have been better, so they are replaced. All of these are needed:

| Step | Criterion |
|---|---|
| 1. Data | Decisions with a known probability, from controlled variation ([ADR 0012](0012-decision-logging-and-controlled-variation.md)) |
| 2. Offline | A doubly robust estimate on logged decisions. The lower limit of its 95% interval is no worse than the rules |
| 3. Support | The estimate covers at least 90% of the decisions where more than one action was acceptable |
| 4. Safety | No choice against a fatigue limit or a pause, in any replayed decision |
| 5. Shadow | The policy ran beside the rules, and each choice used only data known before it |
| 6. Test | A controlled test by account with a measure fixed in advance |
| 7. Approval | A new ADR and the approval of the product owner |

`python -m orchestrator.rl.shadow report` checks steps 2 to 4. It cannot promote anything.

### What runs in shadow

A linear contextual bandit with Thompson sampling. It chooses once per state and has no model of long sequences, which would need far more data than one customer has. The reward is +1 for a reply or a meeting and −3 for an opt-out, within 30 days. It chooses only among actions that the rules accept in that state.

**Staying with the rules engine is an acceptable result.**

## Consequences

- **Positive**: RL research can proceed in parallel without any production risk.
- **Positive**: Auditable rules engine satisfies enterprise buyers who want to understand why an action was recommended.
- **Constraint**: Any PR that imports `orchestrator.rl` from outside `orchestrator/rl/` must be rejected in code review. The CI schema-validation job will include an import boundary check.
- **Operational**: `FEATURE_RL_ORCHESTRATOR=true` must never appear in production `.env` files. Secret scanning should flag it as a misconfiguration.
