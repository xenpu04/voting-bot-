# Voting Bot — Source Foundation

This is the initial source-controlled foundation for a Telegram voting/giveaway bot and its future Creator Mini App. It is a **starter**, not a complete production bot. The remaining screenshots and original source archive will be used to complete the actual business flows.

## Current status

- A minimal Telegram bot entry point with `/start`, `/help` and `/cancel`.
- A main menu matching the visible labels in the first screenshot.
- Menu routes deliberately tell the user when a feature is not configured yet.
- Environment-based settings, numeric Owner ID parsing, `.env.example`, Docker and Railway starter configuration.
- Screenshot-derived feature catalogue, user flows, architecture, security, test plan and missing-screenshot checklist.
- GitHub Actions workflow for running tests.

## Repository structure

```text
.
├── .github/workflows/tests.yml
├── bot/
│   ├── handlers/       # Telegram commands and menu routing
│   ├── keyboards/      # Reply keyboard layouts
│   ├── services/       # Business logic modules (planned)
│   └── storage/        # Database schema/migrations (pending source review)
├── creator/            # Mini App scope and requirements
├── docs/               # Screenshot observations and feature specifications
├── tests/
├── .env.example
├── Dockerfile
├── main.py
├── pyproject.toml
├── railway.toml
└── requirements.txt
```

## Run locally

1. Install Python 3.11+.
2. Create and activate a virtual environment.
3. Install dependencies: `pip install -r requirements.txt`.
4. Copy `.env.example` to `.env` and set a **separate test bot** token.
5. Run `python main.py`.
6. Run tests with `pytest`.

Local `.env` is loaded automatically. Never commit `.env`, tokens, API keys, encryption keys, database files, backups or real participant data.

## Important behavior principles

- The Bot database will remain the source of truth for campaigns, entries and votes.
- Channel Vote buttons should open the Bot with campaign/entry context; the user confirms inside the Bot chat.
- Mini App will not submit votes.
- Single/Multi voting mode is selected by the host per giveaway and stored with that campaign.
- Unknown membership/API failure must not be treated as confirmed non-membership.
- Public cards and shared moderator alerts must redact private Telegram identifiers by default.
- Payments, wallet transactions, premium purchases, referral payouts and external bot connection remain disabled until their exact rules and safety controls are reviewed.
- Published campaigns must not be silently reset or rewritten during upgrades.

## Railway

Use one polling replica per Bot token and attach a persistent volume for the database before enabling persistence. Do not run the same token in polling and webhook mode simultaneously. Deploy with a new test bot first.

## What is not complete yet

Giveaway database/service, registration persistence, host wizard, channel permission checks, moderation, vote/deep-link flow, membership checks, result handling, Mini App frontend/API and financial/reward modules are not implemented in this starter. They are documented in `docs/` and will be built after the remaining screenshots and existing code are reviewed.

## Next screenshots

See [`docs/OPEN-QUESTIONS.md`](docs/OPEN-QUESTIONS.md). Please hide tokens, passwords, private keys and real participant IDs.
