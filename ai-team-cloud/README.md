# AI Team Cloud

A small cloud-hosted Agno team for a free-tier prototype.

## Architecture

- Agno Team in coordinate mode: one central manager and five specialist agents.
- OpenRouter is the primary model gateway. The default model is `openrouter/free`.
- Groq is an optional fallback when `GROQ_API_KEY` is configured.
- FastAPI serves a small Persian RTL web interface and protected API.
- Render Free Web Service is the initial host.

## Important limitations

- Free hosting is for testing, not production uptime. Render Free services can sleep after 15 minutes without traffic and have ephemeral storage.
- The OpenRouter free-model router is rate-limited and model availability can change.
- The five agents are defined, but the manager delegates only when needed. A task can use several model calls.
- This initial version is stateless and has no persistent chat history.
- No shell, filesystem, browser, GitHub, or cloud-account tools are connected. Agents can plan and write code in responses; they cannot claim to have executed it.
- Do not use this prototype for sensitive or production data.

## Required Render environment variables

- `API_TOKEN`: a long private access token generated and stored in the Render dashboard.
- `OPENROUTER_API_KEY`: your own OpenRouter API key, entered only in Render Environment settings.
- `OPENROUTER_MODEL`: optional; defaults to `openrouter/free`.

Optional:
- `GROQ_API_KEY`: your own Groq key. Enables model fallback on eligible provider errors.
- `GROQ_MODEL`: optional; defaults to `openai/gpt-oss-120b`.

Never commit API keys to GitHub or paste them into chat.

## API

- `GET /`: Persian RTL web interface.
- `GET /health`: public health/configuration check; does not disclose secrets.
- `GET /api/agents`: protected specialist list.
- `POST /api/chat`: protected team chat. Send JSON `{"message":"..."}` with `Authorization: Bearer <API_TOKEN>`.

## Local run

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:OPENROUTER_API_KEY = "set-this-securely"
$env:API_TOKEN = "set-a-long-random-token"
uvicorn main:app --host 127.0.0.1 --port 10000
```

For the cloud version, set secrets in the Render dashboard instead of putting them in source files.
