# harmoni · B2B Account Fatigue

> **Know when a key account needs a push, a pause or a conversation, before the deal goes quiet.**

[![CI](https://github.com/OctavioPB/B2B_Account_Fatigue/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/OctavioPB/B2B_Account_Fatigue/actions/workflows/ci.yml)
![Status: Prototype](https://img.shields.io/badge/status-Prototype-C8982A?style=flat-square)
![Python 3.11](https://img.shields.io/badge/Python%203.11-003366?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-003366?style=flat-square)
![Next.js 16](https://img.shields.io/badge/Next.js%2016-003366?style=flat-square)
![Kafka](https://img.shields.io/badge/Kafka-003366?style=flat-square)
![dbt](https://img.shields.io/badge/dbt-003366?style=flat-square)
![License: Proprietary](https://img.shields.io/badge/license-Proprietary-555555?style=flat-square)

harmoni reads marketing and sales activity across everyone involved in a purchase and turns it into one view per account: how tired they are of being contacted, how interested they are, and what to do next.

## The problem

B2B purchases are decided by committees, but most marketing tools treat each person as a separate lead. Sales and marketing send overlapping messages to the same company, important contacts disengage, and nobody can say whether the account as a whole is warming up or going cold.

![Today: the list of decisions, with the reason and the evidence for the first one](docs/images/today.png)

*The start page, **Today**. All screens on this page show the demo, with fictional companies.*

## What it does

| Feature | What it gives you |
|---|---|
| **Fatigue score** | 0–100: is this account being contacted too much? Refreshed every 30 minutes |
| **Intent score** | 0–100: is the buying committee showing real interest? Refreshed every 4 hours |
| **Churn probability** | How likely the account is to be lost |
| **Next best action** | One recommendation per account, such as "Pause outreach", "Share pricing" or "Involve an executive" |
| **Today** | One list of the recommendations and approvals that wait for a person, most urgent first |
| **Recommended pause** | 7 or 30 days when fatigue is high or critical. HubSpot workflows can read it |
| **Outreach Governor** | One place where people, tools and agents ask before they contact an account. Optional |
| **Agent workflows** | Prepare briefs, deal reviews and email drafts. A person approves what they propose. Optional |
| **HubSpot connection** | Reads 90 days of contact and deal activity, then stays up to date. Reads no message content |
| **Webhooks** | Signed notifications when a recommendation or a severity changes |

## Screens

| An account | The Outreach Governor |
|---|---|
| ![Account page with scores, recommendation and recent activity](docs/images/account.png) | ![Governor page with the contact budget of each account](docs/images/governor.png) |

The dashboard also works on a phone:

<img src="docs/images/today-phone.png" alt="Today on a phone" width="260">

## How it works

```mermaid
flowchart LR
    A[CRM · web<br/>email · webinars] --> B[People grouped<br/>into accounts]
    B --> C[Fatigue, intent<br/>and churn scores]
    C --> D[One recommended<br/>action per account]
    D --> E[RevOps dashboard<br/>and webhooks]
```

## Quick start

You need Docker, Python 3.11+ and Node.js 24+. On Windows, after completing [Setup](docs/SETUP.md) once:

```powershell
git clone https://github.com/OctavioPB/B2B_Account_Fatigue.git
cd B2B_Account_Fatigue
copy .env.example .env      # set API_SECRET_KEY, HARMONI_ADMIN_TOKEN and ENCRYPTION_KEY
.\demo.ps1                  # starts the services, applies migrations, opens the dashboard
```

To look around without an account, choose **Try live demo** on the sign-in page. It uses sample data and saves nothing.

On macOS and Linux, follow the step-by-step [Setup](docs/SETUP.md). A built-in generator produces sample CRM events.

## Built with

Python · FastAPI · Next.js · Apache Kafka · Apache Airflow · dbt · PostgreSQL · Redis · scikit-learn · Terraform

## Status and limits

- Prototype. The HubSpot connection is tested against a simulated HubSpot, not yet a real account.
- Scores have not been validated against closed deals from a real company.
- The reinforcement learning recommender is experimental and disabled by default ([decision record](docs/adr/0004-rl-orchestrator-behind-feature-flag.md)).

## Documentation

| Document | What you will find |
|---|---|
| [Setup](docs/SETUP.md) | Installation, migrations and configuration |
| [Architecture](docs/ARCHITECTURE.md) | Scores, components, structure and decisions |
| [Scoring reference](docs/SCORING.md) | Current weights, thresholds and pause durations |
| [API and webhooks](docs/API.md) | Endpoints, events and signatures |
| [Observability](docs/OBSERVABILITY.md) | Dashboards, alerts and logs |
| Runbooks | [Incident response](docs/runbooks/incident_response.md) · [Partner onboarding](docs/runbooks/design_partner_onboarding.md) · [Setup debugging](docs/runbooks/setup_debugging.md) · [Lightdash](docs/runbooks/lightdash.md) |

## License

Proprietary. All rights reserved.

---

<div align="center">

**OPB** · *From Pipeline to Decision*

[Octavio Pérez Bravo](https://github.com/OctavioPB) · Data & AI Strategy Architect

</div>
