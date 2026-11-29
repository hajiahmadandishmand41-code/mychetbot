# AI Team Cloud

Cloud-hosted FastAPI application with one central manager and five specialist roles.

## Model provider and strict free-only routing

The application uses the fixed OpenRouter model route:

`openrouter/free`

The model ID is hard-coded. It is not read from an environment variable or user input. The app does not send a paid model ID, configure a paid fallback, or switch to Pollinations/Groq/Gemini when OpenRouter fails.

OpenRouter documents `openrouter/free` as a router that selects a suitable free model. Free variants have zero model-token pricing, but remain rate-limited. The OpenRouter Free plan currently documents 50 requests per day and 20 requests per minute for free models; provider-side limits may be lower. Check current provider terms before relying on a quota:
- https://openrouter.ai/collections/free-models/
- https://openrouter.ai/pricing

The app adds a stricter in-memory safety cap of 45 model requests per UTC day and reserves at most five requests per task. The cap resets at UTC midnight and also resets when the Render process restarts; OpenRouter's own account limits remain the authoritative external limit. Render Free may sleep or restart.

## Code-managed multi-agent orchestration

Model tool-calling is not required.

1. The central manager asks the model to select up to three relevant specialists.
2. The application validates the selected names against a fixed allow-list.
3. If the selection response is invalid, deterministic keyword routing chooses specialists.
4. Selected specialist prompts run as ordinary text-completion requests, concurrently, with no external tools.
5. The central manager synthesizes the specialist reports.

The five specialists are Research Analyst, Software Architect, Programmer, Security Auditor, and Quality Engineer. One task uses between three and five model requests depending on how many specialist calls succeed. This means the 45-request internal cap is a maximum of roughly nine full tasks per UTC day, not an unlimited agent fleet.

The agents do not have browser, shell, local filesystem, GitHub, or cloud-account access. They can analyze and generate code, but cannot independently execute external actions.

## Required server configuration

Set the following environment variable on the Render service:

- `OPENROUTER_API_KEY`: API key created by the account owner at https://openrouter.ai/settings/keys

Store the key only in Render's secret environment-variable settings. Do not commit it to GitHub, paste it into chat, or put it in the browser or PowerShell. The app reports whether the variable exists without revealing its value.

If the key is missing, the app returns a configuration error before making any model request. No hidden or paid fallback is attempted.

## App sign-in

The existing Pollinations device flow is retained only as an app-session sign-in gate for compatibility with the current browser and PowerShell clients. After Pollinations approves the device, the returned Pollinations API key is validated and immediately discarded; it is not stored, sent to a model, or used for inference. Actual inference uses the server-side OpenRouter key.

The browser stores only the app's opaque session token in `sessionStorage`. The PowerShell helper stores the token locally using Windows DPAPI. In-memory sessions are lost after Render restart/sleep, so the user must sign in again.

## Endpoints

- `GET /` — Persian RTL web UI.
- `GET /health` — public app/provider configuration status; no secret values.
- `GET /api/free-models` — fixed free-route and configuration status.
- `POST /api/auth/device/start` — start app-session sign-in.
- `POST /api/auth/device/poll` — poll for device approval; returns an opaque app session token.
- `GET /api/auth/session` — validate current app session.
- `POST /api/auth/logout` — revoke current in-memory session.
- `POST /api/chat` — run code-managed orchestration on OpenRouter Free.
- `GET /api/agents` — specialist definitions.
- `GET /providers` — directory of public reference repositories (not API-key repositories).

## PowerShell client

`ask.ps1` uses the existing cloud service URL. It checks a locally DPAPI-protected session, starts app-session sign-in when required, submits a task, and opens the result in the browser.

## Important boundaries

- GitHub "awesome" repositories are directories, not stores of working API keys.
- OpenRouter free-tier availability, rate limits, geography, model availability, and provider terms can change.
- A zero-price model route does not mean unlimited capacity or guaranteed uptime.
- This is a prototype, not a production-uptime service.
