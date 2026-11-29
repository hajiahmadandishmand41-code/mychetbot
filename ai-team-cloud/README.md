# AI Team Cloud

A cloud-hosted Python/FastAPI + Agno team with one central manager and five specialist agents.

## Current authentication (no manual API-key entry)

The chat now uses Pollinations BYOP device authorization:

1. Open the service home page and click **اتصال امن حساب هوش مصنوعی**.
2. Sign in to Pollinations and approve the device request in the browser.
3. On the consent screen, set the spending budget to **$0** and grant only text access.
4. The service receives the user-authorized secret key server-side. The user does not copy or paste an API key.

Pollinations device authorization is documented at https://gen.pollinations.ai/docs. A user must still sign in and approve access; no service can safely obtain private account credentials without the account owner's consent.

## Strict zero-cost policy

- The app discovers text models from `GET https://gen.pollinations.ai/text/models`.
- It selects only models whose catalog reports both `promptTextTokens` and `completionTextTokens` as exactly zero and declares tool-calling support (`tools: true` or `capabilities.tool_calling: true`).
- If no model meets those conditions, chat returns a service-unavailable error. It does not fall back to a model with a price.
- A zero-price catalog result and a successful account login do not prove inference works. The first real user request is still an end-to-end test.
- The model catalog and provider terms can change. Recheck the live catalog before relying on a specific model.

## Session and storage limits

- Pollinations secret keys are kept only in the Render process's memory and are not written to GitHub, Render environment variables, browser storage, or logs by this app.
- The browser stores only the app's opaque session token in `sessionStorage`.
- The PowerShell helper stores the app session token locally using Windows DPAPI encryption.
- Render Free can suspend or restart the service. In-memory sessions are lost after a restart/sleep, so the user must approve a new device login. The PowerShell helper detects an expired session and starts the login flow again.
- No account is silently charged by a paid model fallback. The consent budget must remain zero.

## Endpoints

- `GET /` — Persian RTL web UI with Pollinations device authorization.
- `GET /health` — public service and security-policy status.
- `GET /api/free-models` — live zero-price, tool-capable model candidates.
- `POST /api/auth/device/start` — start user device authorization.
- `POST /api/auth/device/poll` — poll for user approval; returns only an app session token to the client.
- `GET /api/auth/session` — validate current app session.
- `POST /api/auth/logout` — revoke current in-memory app session.
- `POST /api/chat` — run the manager and relevant specialists.
- `GET /providers` — directory of public GitHub reference repositories (not key repositories).

## PowerShell client

The file `ask.ps1` uses the existing cloud service URL by default. It checks a locally DPAPI-protected session, opens the Pollinations approval page when necessary, then submits the task.

It does not ask for a provider API key. The user still needs to approve their Pollinations account at first login and again after the Render instance restarts.

## Important boundaries

- GitHub "awesome" repositories are catalogs, not stores of API keys. This service does not collect leaked or third-party credentials.
- No browser, shell, local filesystem, GitHub, or cloud-account tools are attached to the agents. They can analyze and generate code but cannot independently execute external actions.
- The five specialist agents may produce multiple model calls per task; only a verified zero-price model is allowed by this implementation.
- This is a prototype, not a production-uptime service.
