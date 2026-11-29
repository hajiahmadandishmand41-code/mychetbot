import logging
import os
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

import httpx

from agno.agent import Agent
from agno.models.openai import OpenAIChat
from agno.models.openrouter import OpenRouter
from agno.team import Team
from agno.team.mode import TeamMode
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("ai-team-cloud")

APP_NAME = "AI Team Cloud"
API_TOKEN = os.getenv("API_TOKEN", "")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "")
CLOUDFLARE_MODEL = os.getenv("CLOUDFLARE_MODEL", "@cf/zai-org/glm-4.7-flash")
COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
COHERE_MODEL = os.getenv("COHERE_MODEL", "command-a-plus-05-2026")
ZAI_API_KEY = os.getenv("ZAI_API_KEY", "")
ZAI_MODEL = os.getenv("ZAI_MODEL", "glm-4.6")
ZAI_ENABLE_PAID = os.getenv("ZAI_ENABLE_PAID", "").lower() == "true"
SAMBANOVA_API_KEY = os.getenv("SAMBANOVA_API_KEY", "")
SAMBANOVA_MODEL = os.getenv("SAMBANOVA_MODEL", "GLM-5.3")
SAMBANOVA_ENABLE_BILLING = os.getenv("SAMBANOVA_ENABLE_BILLING", "").lower() == "true"
CUSTOM_LLM_API_KEY = os.getenv("CUSTOM_LLM_API_KEY", "")
CUSTOM_LLM_BASE_URL = os.getenv("CUSTOM_LLM_BASE_URL", "")
CUSTOM_LLM_MODEL = os.getenv("CUSTOM_LLM_MODEL", "")
CUSTOM_LLM_NAME = os.getenv("CUSTOM_LLM_NAME", "Custom OpenAI-compatible")
CUSTOM_LLM_ENABLE = os.getenv("CUSTOM_LLM_ENABLE", "").lower() == "true"
POLLINATIONS_MODELS_URL = "https://gen.pollinations.ai/text/models"
POLLINATIONS_API_BASE_URL = "https://gen.pollinations.ai/v1"
POLLINATIONS_MODEL = os.getenv("POLLINATIONS_MODEL", "").strip()
POLLINATIONS_DEVICE_CODE_URL = "https://enter.pollinations.ai/api/device/code"
POLLINATIONS_DEVICE_TOKEN_URL = "https://enter.pollinations.ai/api/device/token"
AI_PROVIDER_ORDER = os.getenv(
    "AI_PROVIDER_ORDER",
    "openrouter,groq,cloudflare,cohere,zai,sambanova,custom",
)

chat_lock = threading.Lock()
auth_lock = threading.RLock()
pending_devices: dict[str, dict[str, Any]] = {}
authorized_sessions: dict[str, dict[str, Any]] = {}
FREE_MODEL_CACHE_SECONDS = 300
free_model_cache: list[str] = []
free_model_cache_at = 0.0


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)


class ChatResponse(BaseModel):
    answer: str
    team: str
    specialists: list[str]
    providers_available: list[str]


SPECIALISTS = [
    {
        "name": "Research Analyst",
        "role": "Analyze questions, identify facts that need verification, separate evidence from assumptions, and prepare structured research plans. Do not pretend to browse the live web.",
        "instructions": [
            "Work as a careful research analyst.",
            "Separate verified facts, assumptions, and unknowns.",
            "Never invent sources, citations, current facts, or research actions.",
        ],
    },
    {
        "name": "Software Architect",
        "role": "Design reliable software systems, APIs, databases, integrations, and implementation plans.",
        "instructions": [
            "Prefer maintainable, secure, testable designs.",
            "Identify trade-offs, dependencies, and failure cases.",
            "Do not claim that code has been built or deployed.",
        ],
    },
    {
        "name": "Programmer",
        "role": "Propose, explain, write, and review code for application development and automation.",
        "instructions": [
            "Write precise, runnable code and explain assumptions.",
            "Never claim to have accessed or changed the user's files or repositories.",
            "Include error handling and validation when appropriate.",
        ],
    },
    {
        "name": "Security Auditor",
        "role": "Review designs and code for authentication, authorization, secrets handling, privacy, and common security flaws.",
        "instructions": [
            "Think defensively and report concrete risks with severity.",
            "Never request passwords or API keys in chat.",
            "Do not recommend exposing secrets or disabling authentication.",
        ],
    },
    {
        "name": "Quality Engineer",
        "role": "Create test plans, identify edge cases, verify assumptions, and review implementation quality.",
        "instructions": [
            "Provide reproducible test cases and expected results.",
            "Point out untested assumptions and limitations.",
            "Do not claim tests were run unless an execution tool actually ran them.",
        ],
    },
]


def make_provider_factories() -> dict[str, tuple[str, Callable[[], Any]]]:
    """Build only providers with explicitly configured credentials.

    OpenAI-compatible providers use Agno's OpenAIChat adapter. Credentials are
    read only from environment variables and are never returned by status APIs.
    """
    factories: dict[str, tuple[str, Callable[[], Any]]] = {}

    if OPENROUTER_API_KEY:
        factories["openrouter"] = (
            "OpenRouter",
            lambda: OpenRouter(
                id=OPENROUTER_MODEL,
                api_key=OPENROUTER_API_KEY,
                max_tokens=1200,
            ),
        )

    if GROQ_API_KEY:
        from agno.models.groq import Groq

        factories["groq"] = (
            "Groq",
            lambda: Groq(id=GROQ_MODEL, api_key=GROQ_API_KEY),
        )

    if CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID:
        factories["cloudflare"] = (
            "Cloudflare Workers AI",
            lambda: OpenAIChat(
                id=CLOUDFLARE_MODEL,
                api_key=CLOUDFLARE_API_TOKEN,
                base_url=(
                    "https://api.cloudflare.com/client/v4/accounts/"
                    f"{CLOUDFLARE_ACCOUNT_ID}/ai/v1"
                ),
                max_tokens=1200,
            ),
        )

    if COHERE_API_KEY:
        factories["cohere"] = (
            "Cohere Trial",
            lambda: OpenAIChat(
                id=COHERE_MODEL,
                api_key=COHERE_API_KEY,
                base_url="https://api.cohere.ai/compatibility/v1",
                max_tokens=1200,
            ),
        )

    # Z.ai general API access can be metered/paid. Require an explicit opt-in.
    if ZAI_API_KEY and ZAI_ENABLE_PAID:
        factories["zai"] = (
            "Z.ai (paid/plan access)",
            lambda: OpenAIChat(
                id=ZAI_MODEL,
                api_key=ZAI_API_KEY,
                base_url="https://api.z.ai/api/paas/v4",
                max_tokens=1200,
            ),
        )

    # SambaNova's free plan requires purchased credits for inference.
    if SAMBANOVA_API_KEY and SAMBANOVA_ENABLE_BILLING:
        factories["sambanova"] = (
            "SambaNova (credits/billing enabled)",
            lambda: OpenAIChat(
                id=SAMBANOVA_MODEL,
                api_key=SAMBANOVA_API_KEY,
                base_url="https://api.sambanova.ai/v1",
                max_tokens=1200,
            ),
        )

    # Generic support for another provider listed in a repository.
    # This is deliberately disabled unless explicitly enabled by the operator.
    if (
        CUSTOM_LLM_ENABLE
        and CUSTOM_LLM_API_KEY
        and CUSTOM_LLM_BASE_URL.startswith("https://")
        and CUSTOM_LLM_MODEL
    ):
        factories["custom"] = (
            CUSTOM_LLM_NAME,
            lambda: OpenAIChat(
                id=CUSTOM_LLM_MODEL,
                api_key=CUSTOM_LLM_API_KEY,
                base_url=CUSTOM_LLM_BASE_URL,
                max_tokens=1200,
            ),
        )

    requested_order = [
        item.strip().lower()
        for item in AI_PROVIDER_ORDER.split(",")
        if item.strip()
    ]
    ordered = {
        key: factories[key]
        for key in requested_order
        if key in factories
    }
    for key, value in factories.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _records_from_catalog(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "models", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _zero_price(pricing: dict[str, Any], names: tuple[str, ...]) -> bool:
    for name in names:
        if name in pricing:
            try:
                return Decimal(str(pricing[name])) == 0
            except (InvalidOperation, TypeError, ValueError):
                return False
    return False


def _supports_tool_calling(model: dict[str, Any]) -> bool:
    capabilities = model.get("capabilities")
    if isinstance(capabilities, dict):
        return capabilities.get("tool_calling") is True
    if isinstance(capabilities, list):
        return "tool_calling" in capabilities
    return model.get("tool_calling") is True


def discover_zero_price_tool_models(force_refresh: bool = False) -> list[str]:
    """Fail closed: only use catalog-listed text models with zero input/output price
    and declared tool-calling support. Never infer that a missing price is free.
    """
    global free_model_cache, free_model_cache_at
    now = time.monotonic()
    with auth_lock:
        if (
            not force_refresh
            and free_model_cache_at
            and now - free_model_cache_at < FREE_MODEL_CACHE_SECONDS
        ):
            return list(free_model_cache)

    try:
        response = httpx.get(POLLINATIONS_MODELS_URL, timeout=12.0)
        response.raise_for_status()
        records = _records_from_catalog(response.json())
        candidates: list[str] = []
        for record in records:
            model_id = record.get("id") or record.get("model") or record.get("name")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            pricing = record.get("pricing")
            if not isinstance(pricing, dict):
                pricing = record
            prompt_is_free = _zero_price(
                pricing,
                ("promptTextTokens", "prompt_text_tokens", "inputTextTokens"),
            )
            completion_is_free = _zero_price(
                pricing,
                ("completionTextTokens", "completion_text_tokens", "outputTextTokens"),
            )
            if prompt_is_free and completion_is_free and _supports_tool_calling(record):
                candidates.append(model_id.strip())

        candidates = sorted(set(candidates))
        with auth_lock:
            free_model_cache = candidates
            free_model_cache_at = time.monotonic()
        return list(candidates)
    except Exception as exc:
        logger.warning("Could not refresh Pollinations model catalog (%s).", type(exc).__name__)
        with auth_lock:
            return list(free_model_cache)


def selected_zero_price_model() -> Optional[str]:
    models = discover_zero_price_tool_models()
    if POLLINATIONS_MODEL:
        return POLLINATIONS_MODEL if POLLINATIONS_MODEL in models else None
    return models[0] if models else None


def make_provider_models(user_api_key: Optional[str] = None) -> list[tuple[str, Any]]:
    """Build only a Pollinations model explicitly authorized by the current user.

    No environment-configured provider is used as a fallback here. This keeps a
    zero-budget session from silently falling through to a billable provider.
    """
    if not user_api_key:
        return []

    model_id = selected_zero_price_model()
    if not model_id:
        return []

    model = OpenAIChat(
        id=model_id,
        api_key=user_api_key,
        base_url=POLLINATIONS_API_BASE_URL,
        max_tokens=1200,
    )
    return [("Pollinations (zero-price text model)", model)]


def build_team(user_api_key: Optional[str] = None) -> Optional[Team]:
    team_models = make_provider_models(user_api_key)
    if not team_models:
        return None

    members = []
    for specialist in SPECIALISTS:
        member_models = make_provider_models(user_api_key)
        members.append(
            Agent(
                name=specialist["name"],
                role=specialist["role"],
                model=member_models[0][1],
                fallback_models=[],
                instructions=specialist["instructions"],
                markdown=True,
            )
        )

    return Team(
        name="Central Manager",
        mode=TeamMode.coordinate,
        model=team_models[0][1],
        fallback_models=[],
        members=members,
        instructions=[
            "You are the central manager of a five-specialist AI team.",
            "Always answer in Persian (Dari), unless the user requests another language.",
            "Analyze the request, delegate only to relevant specialists, and synthesize their findings.",
            "Be accurate, practical, and direct. Clearly state uncertainty and missing information.",
            "Separate verified facts, assumptions, and recommendations.",
            "You currently have no browser, shell, filesystem, GitHub, or cloud-account tools.",
            "Never claim to browse, execute commands, read files, change repositories, deploy services, or perform external actions.",
            "For operations that could delete data, spend money, expose secrets, or affect production, require explicit human approval.",
            "Do not ask the user to paste API keys, passwords, or private tokens into chat.",
            "Use concise Markdown and provide step-by-step commands when useful.",
            "The model is selected only from the live Pollinations text catalog when both input and output token prices are exactly zero and tool calling is enabled.",
        ],
        markdown=True,
        show_members_responses=False,
    )


def session_token_from_header(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def active_session(session_token: Optional[str]) -> Optional[dict[str, Any]]:
    if not session_token:
        return None
    now = time.time()
    with auth_lock:
        session = authorized_sessions.get(session_token)
        if not session:
            return None
        if session.get("expires_at", 0) <= now:
            authorized_sessions.pop(session_token, None)
            return None
        return session


def require_auth(authorization: Optional[str]) -> None:
    supplied = session_token_from_header(authorization)
    if API_TOKEN and supplied and secrets.compare_digest(API_TOKEN, supplied):
        return
    if active_session(supplied):
        return
    raise HTTPException(
        status_code=401,
        detail="Session missing or expired. Connect your Pollinations account again.",
    )


def pollinations_api_key(authorization: Optional[str]) -> Optional[str]:
    supplied = session_token_from_header(authorization)
    session = active_session(supplied)
    if not session:
        return None
    key = session.get("pollinations_api_key")
    return key if isinstance(key, str) and key.startswith("sk_") else None


class DevicePollRequest(BaseModel):
    flow_id: str = Field(min_length=16, max_length=128)


@app.post("/api/auth/device/start")
async def start_pollinations_device_flow() -> dict:
    """Start Pollinations BYOP device authorization without asking for an API key."""
    now = time.time()
    with auth_lock:
        expired_ids = [
            key for key, value in pending_devices.items()
            if value.get("expires_at", 0) <= now
        ]
        for key in expired_ids:
            pending_devices.pop(key, None)
        if len(pending_devices) >= 50:
            raise HTTPException(status_code=429, detail="Too many pending sign-in attempts.")

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(POLLINATIONS_DEVICE_CODE_URL, json={})
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        logger.warning("Could not start Pollinations device authorization (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="Could not start Pollinations sign-in. Try again later.",
        ) from None

    device_code = data.get("device_code")
    verification_uri = data.get("verification_uri_complete") or data.get("verification_uri")
    user_code = data.get("user_code")
    if not all(isinstance(value, str) and value for value in (device_code, verification_uri, user_code)):
        raise HTTPException(status_code=502, detail="Pollinations returned an incomplete device authorization response.")

    flow_id = secrets.token_urlsafe(24)
    interval = max(5, int(data.get("interval", 5)))
    expires_in = max(60, int(data.get("expires_in", 1800)))
    with auth_lock:
        pending_devices[flow_id] = {
            "device_code": device_code,
            "interval": interval,
            "expires_at": time.time() + expires_in,
        }

    return {
        "flow_id": flow_id,
        "verification_uri": verification_uri,
        "verification_uri_complete": data.get("verification_uri_complete") or verification_uri,
        "user_code": user_code,
        "interval": interval,
        "expires_in": expires_in,
        "budget_notice": "On the Pollinations consent screen, keep the spending budget at $0. The server only selects models with exactly zero input and output prices.",
    }


@app.post("/api/auth/device/poll")
async def poll_pollinations_device_flow(request: DevicePollRequest) -> dict:
    with auth_lock:
        flow = pending_devices.get(request.flow_id)
        if not flow:
            raise HTTPException(status_code=404, detail="Sign-in request not found or already completed.")
        if flow.get("expires_at", 0) <= time.time():
            pending_devices.pop(request.flow_id, None)
            raise HTTPException(status_code=410, detail="Sign-in code expired. Start a new sign-in.")

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                POLLINATIONS_DEVICE_TOKEN_URL,
                json={"device_code": flow["device_code"]},
            )
        try:
            data = response.json()
        except ValueError:
            data = {}
    except Exception as exc:
        logger.warning("Pollinations device polling failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Pollinations sign-in could not be checked.") from None

    error = data.get("error")
    if error == "authorization_pending":
        return {"status": "pending", "interval": flow["interval"]}
    if error == "slow_down":
        with auth_lock:
            if request.flow_id in pending_devices:
                pending_devices[request.flow_id]["interval"] = min(30, int(flow["interval"]) + 5)
        return {"status": "pending", "interval": min(30, int(flow["interval"]) + 5)}
    if error:
        with auth_lock:
            pending_devices.pop(request.flow_id, None)
        raise HTTPException(status_code=400, detail="Pollinations authorization was not completed: " + str(error))

    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail="Pollinations returned an unexpected sign-in response.")

    api_key = data.get("access_token")
    if not isinstance(api_key, str) or not api_key.startswith("sk_"):
        raise HTTPException(status_code=502, detail="Pollinations did not return a valid authorized session.")

    expires_in = max(60, int(data.get("expires_in", 604800)))
    local_session_token = secrets.token_urlsafe(36)
    with auth_lock:
        pending_devices.pop(request.flow_id, None)
        authorized_sessions[local_session_token] = {
            "pollinations_api_key": api_key,
            "expires_at": time.time() + expires_in,
        }

    return {
        "status": "authorized",
        "session_token": local_session_token,
        "expires_in": expires_in,
        "provider": "Pollinations",
    }


@app.get("/api/auth/session")
def check_local_session(authorization: Optional[str] = Header(default=None)) -> dict:
    session = active_session(session_token_from_header(authorization))
    return {
        "authenticated": bool(session),
        "expires_at": int(session["expires_at"]) if session else None,
        "provider": "Pollinations" if session else None,
    }


@app.post("/api/auth/logout")
def logout_local_session(authorization: Optional[str] = Header(default=None)) -> dict:
    supplied = session_token_from_header(authorization)
    with auth_lock:
        removed = authorized_sessions.pop(supplied, None) is not None if supplied else False
    return {"logged_out": removed}


@app.get("/api/free-models")
def api_free_models() -> dict:
    models = discover_zero_price_tool_models()
    return {
        "count": len(models),
        "models": models,
        "selection_policy": "Only models whose live catalog input and output text-token prices are both exactly zero and whose catalog declares tool-calling support.",
        "paid_fallbacks_enabled": False,
    }


app = FastAPI(
    title=APP_NAME,
    version="0.1.0",
    description="A protected, cloud-hosted Agno team with five specialist agents.",
)


def require_auth(authorization: Optional[str]) -> None:
    supplied = session_token_from_header(authorization)
    if API_TOKEN and supplied and secrets.compare_digest(API_TOKEN, supplied):
        return
    if active_session(supplied):
        return
    raise HTTPException(
        status_code=401,
        detail="Session missing or expired. Connect your Pollinations account again.",
    )


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>تیم هوش مصنوعی ابری</title>
<style>
*{box-sizing:border-box}
body{font-family:Tahoma,Arial,sans-serif;background:#f3f5f7;color:#18212b;margin:0;padding:20px;line-height:2}
main{max-width:900px;margin:22px auto;background:#fff;border:1px solid #e2e7eb;border-radius:18px;padding:24px}
h1{font-size:25px;margin:0;color:#176b48}
p{color:#52606d}
textarea{width:100%;font:inherit;padding:12px;border:1px solid #cbd5df;border-radius:10px;min-height:145px;margin:10px 0;resize:vertical}
button{background:#176b48;color:white;border:0;padding:12px 20px;border-radius:10px;font:inherit;cursor:pointer;margin:4px}
button:disabled{opacity:.5;cursor:not-allowed}
.secondary{background:#475569}
#answer,#signin{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:16px;background:#f7f9fa;padding:16px;border-radius:10px}
#signin{background:#f0f7f2;border:1px solid #d5e8dc}
.small{font-size:12px;color:#64748b}
.code{font-size:22px;letter-spacing:2px;font-weight:bold;direction:ltr;display:inline-block}
a{color:#176b48}
.status{font-weight:bold}
</style>
</head>
<body>
<main>
<h1>مدیر مرکزی تیم هوش مصنوعی</h1>
<p>برای فعال‌کردن تیم، حساب Pollinations خود را یک‌بار تأیید کن. نیازی به ساخت، کپی یا واردکردن دستی API Key نیست.</p>
<div id="signin">
  <div class="status" id="auth-status">وضعیت اتصال: هنوز وارد نشده‌ای.</div>
  <button id="connect">اتصال امن حساب هوش مصنوعی</button>
  <button id="logout" class="secondary" hidden>قطع اتصال</button>
  <div id="device-info"></div>
  <p class="small">در صفحهٔ تأیید ارائه‌دهنده، سقف مصرف را روی ۰ دالر نگه‌دار و دسترسی را فقط به متن محدود کن. این برنامه فقط مدلی را اجرا می‌کند که قیمت ورودی و خروجی آن در فهرست زنده دقیقاً صفر باشد؛ مدل پولی جایگزین نمی‌شود.</p>
</div>
<p id="model-status" class="small">در حال بررسی مدل‌های متنی واقعاً رایگان و دارای ابزار...</p>
<label for="message"><strong>درخواست خود را بنویس</strong></label>
<textarea id="message" placeholder="مثلاً: برای ساخت یک برنامهٔ امن، معماری، کد و مراحل آزمایش را طراحی کن." disabled></textarea>
<button id="send" disabled>ارسال به مدیر مرکزی</button>
<div id="answer">پاسخ تیم اینجا نمایش داده می‌شود.</div>
<p class="small">کلید Pollinations در حافظهٔ سرور نگهداری می‌شود و در GitHub، فایل‌ها یا متغیرهای Render ذخیره نمی‌شود. توکن نشست محلی فقط در حافظهٔ نشست مرورگر نگهداری می‌شود.</p>
<p><a href="/providers">مشاهدهٔ فهرست مخزن‌های راهنمای API</a> · <a href="/health">وضعیت سرویس</a></p>
</main>
<script>
const connectButton=document.getElementById('connect');
const logoutButton=document.getElementById('logout');
const authStatus=document.getElementById('auth-status');
const deviceInfo=document.getElementById('device-info');
const modelStatus=document.getElementById('model-status');
const messageBox=document.getElementById('message');
const sendButton=document.getElementById('send');
const answerBox=document.getElementById('answer');
let sessionToken=sessionStorage.getItem('aiTeamSession')||'';
let freeModelCount=0;

function setConnected(value){
  authStatus.textContent=value?'وضعیت اتصال: حساب Pollinations متصل است.':'وضعیت اتصال: هنوز وارد نشده‌ای.';
  messageBox.disabled=!value||freeModelCount===0;
  sendButton.disabled=!value||freeModelCount===0;
  logoutButton.hidden=!value;
  connectButton.hidden=value;
}
async function refreshModels(){
  try{
    const response=await fetch('/api/free-models',{cache:'no-store'});
    const data=await response.json();
    freeModelCount=Number(data.count||0);
    modelStatus.textContent=freeModelCount
      ? 'مدل‌های متنی با قیمت صفر و پشتیبانی از ابزار پیدا شد: '+freeModelCount+' مدل.'
      : 'اکنون هیچ مدل متنی با قیمت صفر و پشتیبانی از ابزار در فهرست زنده تأیید نشد؛ هیچ مدل پولی استفاده نخواهد شد.';
  }catch(e){
    modelStatus.textContent='فهرست مدل‌های رایگان در دسترس نیست؛ بعداً دوباره بررسی کن.';
    freeModelCount=0;
  }
}
async function validateSession(){
  if(!sessionToken){setConnected(false);return;}
  try{
    const response=await fetch('/api/auth/session',{headers:{'Authorization':'Bearer '+sessionToken}});
    const data=await response.json();
    if(data.authenticated){setConnected(true);return;}
  }catch(e){}
  sessionToken='';
  sessionStorage.removeItem('aiTeamSession');
  setConnected(false);
}
connectButton.addEventListener('click',async()=>{
  connectButton.disabled=true;
  deviceInfo.textContent='در حال ساخت درخواست ورود امن...';
  let authWindow=window.open('about:blank','_blank');
  try{
    const response=await fetch('/api/auth/device/start',{method:'POST'});
    const data=await response.json();
    if(!response.ok) throw new Error(data.detail||('HTTP '+response.status));
    const verifyUrl=data.verification_uri_complete||data.verification_uri;
    if(authWindow){authWindow.location=verifyUrl;}
    deviceInfo.innerHTML='این پیوند را باز کن: <a target="_blank" rel="noopener noreferrer"></a><br>کد تأیید: <span class="code"></span><br><span class="small">پس از ورود و تأیید در Pollinations، این صفحه خودکار ادامه می‌دهد.</span>';
    deviceInfo.querySelector('a').href=verifyUrl;
    deviceInfo.querySelector('a').textContent=verifyUrl;
    deviceInfo.querySelector('.code').textContent=data.user_code;
    const deadline=Date.now()+Number(data.expires_in||1800)*1000;
    let interval=Math.max(5,Number(data.interval||5));
    while(Date.now()<deadline){
      await new Promise(resolve=>setTimeout(resolve,interval*1000));
      const pollResponse=await fetch('/api/auth/device/poll',{
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({flow_id:data.flow_id})
      });
      const poll=await pollResponse.json();
      if(poll.status==='authorized'){
        sessionToken=poll.session_token;
        sessionStorage.setItem('aiTeamSession',sessionToken);
        deviceInfo.textContent='اتصال موفق شد. حالا می‌توانی درخواست بفرستی.';
        setConnected(true);
        if(authWindow&&!authWindow.closed) authWindow.close();
        return;
      }
      if(!pollResponse.ok) throw new Error(poll.detail||'خطا در تأیید حساب');
      interval=Math.max(interval,Number(poll.interval||interval));
    }
    throw new Error('کد ورود منقضی شد؛ دوباره تلاش کن.');
  }catch(error){
    if(authWindow&&!authWindow.closed) authWindow.close();
    deviceInfo.textContent='خطا: '+error.message;
  }finally{
    connectButton.disabled=false;
  }
});
logoutButton.addEventListener('click',async()=>{
  try{await fetch('/api/auth/logout',{method:'POST',headers:{'Authorization':'Bearer '+sessionToken}});}catch(e){}
  sessionToken='';
  sessionStorage.removeItem('aiTeamSession');
  setConnected(false);
  answerBox.textContent='اتصال قطع شد.';
});
sendButton.addEventListener('click',async()=>{
  const message=messageBox.value.trim();
  if(!sessionToken||!message)return;
  sendButton.disabled=true;
  answerBox.textContent='در حال اجرای مدیر مرکزی و متخصصان...';
  try{
    const response=await fetch('/api/chat',{
      method:'POST',
      headers:{'Content-Type':'application/json','Authorization':'Bearer '+sessionToken},
      body:JSON.stringify({message})
    });
    const data=await response.json();
    if(!response.ok) throw new Error(data.detail||('HTTP '+response.status));
    answerBox.textContent=data.answer;
  }catch(error){
    answerBox.textContent='خطا: '+error.message;
  }finally{
    sendButton.disabled=false;
  }
});
(async()=>{await refreshModels();await validateSession();})();
</script>
</body>
</html>"""


PROVIDER_REPOSITORIES = [
    {
        "name": "devanasolver / awesome-free-llm-apis",
        "url": "https://github.com/devanasolver/awesome-free-llm-apis",
        "kind": "فهرست گزینش‌شده",
        "description": "فهرست پلن‌های رایگان دائمی، گزینه‌های freemium و اعتبارهای آزمایشی؛ README اعلام کرده در ۱۸ اکتبر ۲۰۲۶ اسناد رسمی را بررسی کرده است.",
        "note": "مخزن تصریح می‌کند که هیچ API Key منتشر نمی‌کند."
    },
    {
        "name": "mnfst / awesome-free-llm-apis",
        "url": "https://github.com/mnfst/awesome-free-llm-apis",
        "kind": "فهرست API متنی",
        "description": "فهرست ارائه‌دهندگان مدل‌های زبانی با پلن رایگان دائمی؛ لینک هر ارائه‌دهنده به صفحه رسمی دریافت کلید اشاره می‌کند.",
        "note": "اطلاعات پلن و سهمیه را قبل از استفاده در وب‌سایت ارائه‌دهنده دوباره بررسی کنید."
    },
    {
        "name": "pacocartones / free-llm-api-hub",
        "url": "https://github.com/pacocartones/free-llm-api-hub",
        "kind": "هاب تجمیع‌کننده",
        "description": "کاتالوگ APIهای مدل‌های زبانی و مدل‌های دیگر؛ README در ۲۹ نوامبر ۲۰۲۶ از ۹۵ ارائه‌دهنده و بررسی منبع‌محور صحبت می‌کند.",
        "note": "عدد و سهمیه‌ها ادعای README هستند و باید در اسناد رسمی ارائه‌دهنده تأیید شوند."
    },
    {
        "name": "mvalentsev / awesome-free-ai-coding",
        "url": "https://github.com/mvalentsev/awesome-free-ai-coding",
        "kind": "ابزارهای کدنویسی AI",
        "description": "فهرست پیشنهادهای رایگان برای ابزارهای کدنویسی هوش مصنوعی، مدل‌ها و سرویس‌های سازگار با API؛ README تاریخ‌های بررسی از ۱۶ نوامبر ۲۰۲۶ به بعد را نشان می‌دهد.",
        "note": "همه موارد این مخزن API عمومی برای اتصال مستقیم به Agno نیستند."
    },
    {
        "name": "open-free-llm-api / awesome-freellm-apis",
        "url": "https://github.com/open-free-llm-api/awesome-freellm-apis",
        "kind": "دایرکتوری مدل‌ها",
        "description": "دایرکتوری مدل‌های رایگان با صفحه مرور مدل‌ها، playground و ابزار ساخت تنظیمات اتصال در freellm.net؛ README بیش از ۲۹۳ مدل/API از ۲۳ ارائه‌دهنده را ادعا می‌کند.",
        "note": "آمار کاتالوگ تغییر می‌کند؛ کلید فقط از وب‌سایت رسمی ارائه‌دهنده ساخته شود."
    },
    {
        "name": "golapkamal / awesome-free-llm-apis",
        "url": "https://github.com/golapkamal/awesome-free-llm-apis",
        "kind": "نسخه هم‌خانواده freellm.net",
        "description": "README از همان ساختار freellm.net و ابزارهای مرور مدل و تنظیمات اتصال استفاده می‌کند؛ آمار اعلام‌شده با نسخه‌های دیگر یکسان نیست.",
        "note": "آن را منبع مستقل از مخزن شماره ۵ حساب نکنید؛ آمار ۴۹۰+ و ۳۱ ارائه‌دهنده، ادعای README همین مخزن است."
    },
    {
        "name": "KALIandtherobot / awesome-free-llm-apis",
        "url": "https://github.com/KALIandtherobot/awesome-free-llm-apis",
        "kind": "نسخه هم‌خانواده freellm.net",
        "description": "فهرست مشابه با پیوند به freellm.net؛ README آن ۱۲۹+ API و ۱۷ ارائه‌دهنده را ذکر می‌کند.",
        "note": "آخرین تاریخ به‌روزرسانی درج‌شده در README برابر ۱۴ مه ۲۰۲۶ است؛ نسبت به امروز قدیمی‌تر است."
    },
    {
        "name": "ngwilson72-spec / awesome-freellm-apis",
        "url": "https://github.com/ngwilson72-spec/awesome-freellm-apis",
        "kind": "نسخه هم‌خانواده freellm.net",
        "description": "ساختار و پیوندهای freellm.net را دارد؛ README آن ۴۲۴+ API از ۳۰ ارائه‌دهنده را ادعا می‌کند.",
        "note": "با نسخه‌های دیگر هم‌پوشانی دارد و آمار README را نباید سهمیه تضمین‌شده دانست."
    }
]


@app.get("/providers", response_class=HTMLResponse)
def providers() -> str:
    cards = [
        (
            "devanasolver / awesome-free-llm-apis",
            "https://github.com/devanasolver/awesome-free-llm-apis",
            "فهرست گزینش‌شده",
            "پلن‌های رایگان دائمی، freemium و اعتبارهای آزمایشی؛ اعلام بررسی اسناد رسمی در ۱۸ اکتبر ۲۰۲۶.",
            "مخزن می‌گوید هیچ API Key منتشر نمی‌کند."
        ),
        (
            "mnfst / awesome-free-llm-apis",
            "https://github.com/mnfst/awesome-free-llm-apis",
            "فهرست API متنی",
            "ارائه‌دهندگان دارای پلن رایگان دائمی و لینک صفحات رسمی ساخت کلید.",
            "محدودیت هر پلن را در سایت اصلی بررسی کنید."
        ),
        (
            "pacocartones / free-llm-api-hub",
            "https://github.com/pacocartones/free-llm-api-hub",
            "هاب تجمیع‌کننده",
            "کاتالوگ API؛ README در ۲۹ نوامبر ۲۰۲۶ از ۹۵ ارائه‌دهنده و بررسی منبع‌محور خبر می‌دهد.",
            "آمار README است، نه تضمین سهمیه."
        ),
        (
            "mvalentsev / awesome-free-ai-coding",
            "https://github.com/mvalentsev/awesome-free-ai-coding",
            "ابزارهای کدنویسی AI",
            "پیشنهادهای رایگان ابزارهای کدنویسی، مدل‌ها و سرویس‌های API.",
            "همه پیشنهادها API قابل اتصال به Agno نیستند."
        ),
        (
            "open-free-llm-api / awesome-freellm-apis",
            "https://github.com/open-free-llm-api/awesome-freellm-apis",
            "دایرکتوری مدل‌ها",
            "فهرست freellm.net با مرور مدل‌ها، playground و سازنده تنظیمات اتصال.",
            "README ادعای ۲۹۳+ مدل/API از ۲۳ ارائه‌دهنده دارد."
        ),
        (
            "golapkamal / awesome-free-llm-apis",
            "https://github.com/golapkamal/awesome-free-llm-apis",
            "نسخه هم‌خانواده freellm.net",
            "ساختار و ابزارهای مشابه freellm.net؛ آمار متفاوت با نسخه‌های دیگر.",
            "منبع مستقل از شماره ۵ محسوب نشود."
        ),
        (
            "KALIandtherobot / awesome-free-llm-apis",
            "https://github.com/KALIandtherobot/awesome-free-llm-apis",
            "نسخه هم‌خانواده freellm.net",
            "README از ۱۲۹+ API و ۱۷ ارائه‌دهنده نام می‌برد.",
            "تاریخ به‌روزرسانی درج‌شده: ۱۴ مه ۲۰۲۶."
        ),
        (
            "ngwilson72-spec / awesome-freellm-apis",
            "https://github.com/ngwilson72-spec/awesome-freellm-apis",
            "نسخه هم‌خانواده freellm.net",
            "ساختار مشابه freellm.net؛ README از ۴۲۴+ API و ۳۰ ارائه‌دهنده می‌گوید.",
            "با نسخه‌های دیگر هم‌پوشانی دارد."
        ),
    ]
    items = ""
    for name, url, kind, description, note in cards:
        items += (
            f'<article class="card"><div class="tag">{kind}</div>'
            f'<h2>{name}</h2><p>{description}</p>'
            f'<p class="note">{note}</p>'
            f'<a href="{url}" target="_blank" rel="noopener noreferrer">بازکردن مخزن در GitHub ↗</a></article>'
        )

    return """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>منابع API رایگان | AI Team Cloud</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:24px;background:#f3f5f7;color:#18212b;font-family:Tahoma,Arial,sans-serif;line-height:2}
main{max-width:1050px;margin:20px auto}
header,.warning,.card{background:#fff;border:1px solid #e1e7eb;border-radius:16px;padding:20px}
header{margin-bottom:16px}
h1{font-size:25px;color:#176b48;margin:0 0 8px}
h2{font-size:17px;margin:8px 0}
p{margin:6px 0;color:#52606d}
.warning{border-right:5px solid #bd7b22;margin-bottom:18px;background:#fffaf0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}
.card{display:flex;flex-direction:column;align-items:flex-start}
.card a{margin-top:auto;color:#176b48;font-weight:bold;text-decoration:none;padding-top:10px}
.tag{font-size:12px;background:#edf5f0;color:#176b48;padding:2px 10px;border-radius:20px}
.note{font-size:13px;color:#8a5b18;background:#fff8e9;padding:8px 10px;border-radius:8px}
.toplink{color:#176b48;text-decoration:none}
footer{padding:18px 4px;color:#64748b;font-size:12px}
</style>
</head>
<body><main>
<header>
<h1>هشت مخزن راهنمای API هوش مصنوعی</h1>
<p>این صفحه فقط کاتالوگ منابع عمومی GitHub است؛ هیچ کلید API در آن ذخیره یا استخراج نمی‌شود.</p>
<a class="toplink" href="/">بازگشت به صفحه اصلی تیم</a>
</header>
<section class="warning">
<strong>هشدار امنیتی:</strong>
مخازن GitHub فقط فهرست راهنما هستند و کلید API آماده ارائه نمی‌کنند. این سرور کلیدهای افشاشده را جمع‌آوری یا استفاده نمی‌کند. فقط کلیدهایی را در Render ذخیره کن که خودت از ارائه‌دهنده گرفته‌ای.
</section>
<section class="card" style="margin-bottom:18px">
<h2>اتصال‌های واقعی پشتیبانی‌شده در سرور</h2>
<p>ترتیب پیش‌فرض مسیریابی: OpenRouter ← Groq ← Cloudflare Workers AI ← Cohere Trial. در صورت شکست خطای قابل‌بازیابی از ارائه‌دهنده، Agno مدل پشتیبان بعدی را امتحان می‌کند.</p>
<p>اتصال‌های Z.ai و SambaNova به دلیل احتمال مصرف اعتبار/هزینه، تا زمان فعال‌سازی صریح در تنظیمات Render خاموش هستند.</p>
<p id="provider-status" class="note">در حال بررسی اینکه کدام کلیدها در Render تنظیم شده‌اند...</p>
<div class="links">
<a href="https://openrouter.ai/keys" target="_blank" rel="noopener noreferrer">کلید OpenRouter</a> ·
<a href="https://console.groq.com/keys" target="_blank" rel="noopener noreferrer">کلید Groq</a> ·
<a href="https://dash.cloudflare.com/" target="_blank" rel="noopener noreferrer">Cloudflare Workers AI</a> ·
<a href="https://dashboard.cohere.com/api-keys" target="_blank" rel="noopener noreferrer">کلید آزمایشی Cohere</a>
</div>
<p class="small">نام متغیرهای Render: OPENROUTER_API_KEY، GROQ_API_KEY، CLOUDFLARE_API_TOKEN و CLOUDFLARE_ACCOUNT_ID، COHERE_API_KEY. مقدار کلیدها فقط باید داخل Render وارد شود.</p>
</section>
<section class="grid">""" + items + """</section>
<footer>پلن رایگان، دسترسی از کشور، محدودیت نرخ و قیمت‌ها ممکن است تغییر کنند. پیش از استفاده، مستندات رسمی ارائه‌دهنده را بررسی کن. داشتن چند مخزن به معنای داشتن چند منبع مستقل یا چند برابر شدن سهمیه نیست.</footer>
</main>
<script>
fetch('/health').then(response=>response.json()).then(data=>{
 const configured=data.providers_configured||{};
 const labels={
  openrouter:'OpenRouter',
  groq:'Groq',
  cloudflare_workers_ai:'Cloudflare Workers AI',
  cohere_trial:'Cohere Trial',
  zai_key_present_but_paid_opt_in_required:'Z.ai (paid opt-in)',
  sambanova_key_present_but_billing_opt_in_required:'SambaNova (credits/billing opt-in)',
  custom_openai_compatible:'Custom API'
 };
 const active=Object.entries(configured).filter(([key,value])=>value).map(([key])=>labels[key]||key);
 document.getElementById('provider-status').textContent=active.length
  ? 'کلیدهای تنظیم‌شده در Render: '+active.join('، ')+'. اعتبار واقعی کلید و سهمیه هنوز آزمایش نشده است.'
  : 'فعلاً هیچ کلید ارائه‌دهنده‌ای در Render شناسایی نشد. برای فعال‌سازی، کلید شخصی را در Environment وارد کن.';
}).catch(()=>{document.getElementById('provider-status').textContent='وضعیت اتصال فعلاً قابل دریافت نیست.';});
</script>
</body></html>"""


@app.get("/api/providers")
def api_providers() -> dict:
    return {
        "items": PROVIDER_REPOSITORIES,
        "warning": "Repository links only. No public or leaked API keys are collected or stored."
    }



@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "ai-team-cloud",
        "version": "0.2.0",
        "chat_authentication": "Pollinations BYOP device authorization; no manually entered provider key",
        "pollinations_device_flow_enabled": True,
        "api_token_configured": bool(API_TOKEN),
        "providers_configured": provider_configuration_status(),
        "provider_fallback_order": [],
        "paid_provider_fallbacks_enabled": False,
    }


@app.get("/api/providers/status")
def providers_status(authorization: Optional[str] = Header(default=None)) -> dict:
    require_auth(authorization)
    return {
        "configured": provider_configuration_status(),
        "fallback_order": configured_provider_names(),
        "note": (
            "Configured means credentials are present; it does not prove that the "
            "provider key is valid, the account is eligible, or quota remains."
        ),
    }


@app.get("/api/agents")
def agents(authorization: Optional[str] = Header(default=None)) -> dict:
    require_auth(authorization)
    return {
        "manager": "Central Manager",
        "mode": "coordinate",
        "specialists": [
            {"name": item["name"], "role": item["role"]} for item in SPECIALISTS
        ],
    }


@app.post("/api/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    authorization: Optional[str] = Header(default=None),
) -> ChatResponse:
    user_api_key = pollinations_api_key(authorization)
    if not user_api_key:
        raise HTTPException(
            status_code=401,
            detail="Sign in with Pollinations first. No API key needs to be copied or pasted.",
        )

    selected_model = selected_zero_price_model()
    if not selected_model:
        raise HTTPException(
            status_code=503,
            detail=(
                "No live Pollinations text model currently meets the strict free-only rule "
                "(zero input price, zero output price, and tool-calling support). "
                "No paid model or paid fallback was used."
            ),
        )

    if not chat_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Another team task is running. Try again shortly.",
        )

    try:
        team = build_team(user_api_key)
        if team is None:
            raise HTTPException(
                status_code=503,
                detail="A verified zero-price tool-calling model is not currently available.",
            )

        result = team.run(request.message)
        content = getattr(result, "content", None)
        if content is None or not str(content).strip():
            raise HTTPException(
                status_code=502,
                detail="The model returned an empty response. Check Pollinations availability and account limits.",
            )

        return ChatResponse(
            answer=str(content),
            team="Central Manager",
            specialists=[item["name"] for item in SPECIALISTS],
            providers_available=[f"Pollinations: {selected_model} (catalog-listed zero-price model)"],
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Team execution failed (%s). Authorization credentials are not logged.", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="Team execution failed. Check service status and provider availability; secret values are not returned.",
        ) from None
    finally:
        chat_lock.release()
