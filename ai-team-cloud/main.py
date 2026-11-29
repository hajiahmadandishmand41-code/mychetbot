import json
import logging
from collections import deque
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from openai import OpenAI
from openai import APIError, APIConnectionError, RateLimitError
from pydantic import BaseModel, Field

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("ai-team-cloud")

APP_NAME = "AI Team Cloud"
API_TOKEN = os.getenv("API_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_API_BASE_URL = "https://openrouter.ai/api/v1"
# Fixed free-only router. Never read a paid model ID from an environment variable.
OPENROUTER_MODEL = "openrouter/free"
OPENROUTER_DAILY_CALL_LIMIT = 45
OPENROUTER_CALLS_PER_MINUTE_LIMIT = 18
MAX_MODEL_CALLS_PER_TASK = 5
MAX_SPECIALISTS_PER_TASK = 3

POLLINATIONS_DEVICE_CODE_URL = "https://enter.pollinations.ai/api/device/code"
POLLINATIONS_DEVICE_TOKEN_URL = "https://enter.pollinations.ai/api/device/token"

chat_lock = threading.Lock()
auth_lock = threading.RLock()
pending_devices: dict[str, dict[str, Any]] = {}
authorized_sessions: dict[str, dict[str, Any]] = {}

quota_lock = threading.Lock()
quota_day = datetime.now(timezone.utc).date().isoformat()
quota_used = 0
quota_reserved = 0
minute_calls: deque[float] = deque()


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


def _reset_quota_day_locked() -> None:
    """Reset the in-memory safety counter at UTC midnight."""
    global quota_day, quota_used, quota_reserved
    today = datetime.now(timezone.utc).date().isoformat()
    if today != quota_day:
        quota_day = today
        quota_used = 0
        quota_reserved = 0


def reserve_task_budget(max_calls: int = MAX_MODEL_CALLS_PER_TASK) -> dict[str, Any]:
    """Reserve enough of the daily free-tier budget before starting a task."""
    global quota_reserved
    with quota_lock:
        _reset_quota_day_locked()
        if quota_used + quota_reserved + max_calls > OPENROUTER_DAILY_CALL_LIMIT:
            remaining = max(0, OPENROUTER_DAILY_CALL_LIMIT - quota_used - quota_reserved)
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Daily safety limit reached. The app allows at most "
                    f"{OPENROUTER_DAILY_CALL_LIMIT} model requests per UTC day and "
                    f"reserves up to {max_calls} per task. Remaining request slots: {remaining}."
                ),
            )
        quota_reserved += max_calls
        return {"day": quota_day, "reserved": max_calls, "used": 0}


def consume_task_slot(reservation: dict[str, Any]) -> None:
    """Count every outbound attempt conservatively, including failed attempts."""
    global quota_used, quota_reserved
    with quota_lock:
        _reset_quota_day_locked()
        if reservation.get("day") != quota_day:
            raise HTTPException(status_code=429, detail="Daily quota window changed. Please retry.")
        now = time.monotonic()
        while minute_calls and now - minute_calls[0] >= 60:
            minute_calls.popleft()
        if len(minute_calls) >= OPENROUTER_CALLS_PER_MINUTE_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="The app's per-minute safety limit was reached. Wait one minute; no paid fallback was attempted.",
            )
        if reservation["used"] >= reservation["reserved"]:
            raise HTTPException(status_code=429, detail="Internal model-call budget exhausted.")
        minute_calls.append(now)
        reservation["used"] += 1
        quota_used += 1
        quota_reserved = max(0, quota_reserved - 1)


def release_unused_task_slots(reservation: Optional[dict[str, Any]]) -> None:
    global quota_reserved
    if not reservation:
        return
    unused = max(0, int(reservation.get("reserved", 0)) - int(reservation.get("used", 0)))
    with quota_lock:
        _reset_quota_day_locked()
        if reservation.get("day") == quota_day:
            quota_reserved = max(0, quota_reserved - unused)


def build_openrouter_client() -> OpenAI:
    if not OPENROUTER_API_KEY:
        raise HTTPException(
            status_code=503,
            detail=(
                "The cloud service has no OPENROUTER_API_KEY configured. "
                "Add an OpenRouter API key to the Render service environment. "
                "No model request was sent."
            ),
        )
    return OpenAI(
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_API_BASE_URL,
        timeout=55.0,
        max_retries=0,
        default_headers={
            "HTTP-Referer": "https://ai-team-cloud.onrender.com",
            "X-Title": "AI Team Cloud",
        },
    )


def call_free_model(
    client: OpenAI,
    reservation: dict[str, Any],
    messages: list[dict[str, str]],
    max_tokens: int,
) -> str:
    """Call only OpenRouter's documented free-model router; no paid model ID is accepted."""
    consume_task_slot(reservation)
    response = client.chat.completions.create(
        model=OPENROUTER_MODEL,
        messages=messages,
        max_tokens=max_tokens,
    )
    if not response.choices:
        logger.warning(
            "OpenRouter returned no choices (model=%s, id=%s).",
            getattr(response, "model", None),
            getattr(response, "id", None),
        )
        raise RuntimeError("OpenRouter returned no completion choices.")

    choice = response.choices[0]
    message = choice.message
    content = getattr(message, "content", None)

    if isinstance(content, str):
        text_content = content.strip()
    elif isinstance(content, list):
        text_parts = []
        for part in content:
            if isinstance(part, dict):
                value = part.get("text")
            else:
                value = getattr(part, "text", None)
            if isinstance(value, str) and value.strip():
                text_parts.append(value.strip())
        text_content = "\\n".join(text_parts).strip()
    else:
        text_content = ""

    if not text_content:
        refusal = getattr(message, "refusal", None)
        tool_calls = getattr(message, "tool_calls", None)
        logger.warning(
            "OpenRouter returned no usable text (model=%s, finish_reason=%s, "
            "content_type=%s, refusal_present=%s, tool_calls=%s).",
            getattr(response, "model", None),
            getattr(choice, "finish_reason", None),
            type(content).__name__,
            bool(refusal),
            len(tool_calls) if tool_calls else 0,
        )
        raise RuntimeError("The free model returned no usable text content.")

    return text_content


def heuristic_specialist_selection(message: str) -> list[str]:
    """Safe deterministic routing fallback if the model's JSON plan is malformed."""
    text = message.casefold()
    groups = {
        "Research Analyst": (
            "تحقیق", "منبع", "مقاله", "مقایسه", "تحلیل", "اطلاعات", "پژوهش",
            "research", "source", "compare", "latest", "current",
        ),
        "Software Architect": (
            "معماری", "طراحی سیستم", "ساختار", "api", "پایگاه داده", "دیتابیس",
            "architecture", "database", "design", "system",
        ),
        "Programmer": (
            "کد", "برنامه", "پایتون", "پاورشل", "باگ", "خطا", "اسکریپت",
            "code", "program", "python", "powershell", "bug", "script",
        ),
        "Security Auditor": (
            "امنیت", "هک", "آسیب‌پذیری", "رمز", "توکن", "کلید", "security",
            "hack", "vulnerability", "secret", "token", "audit",
        ),
        "Quality Engineer": (
            "تست", "آزمایش", "بررسی", "بازبینی", "کیفیت", "خطایابی",
            "test", "review", "quality", "debug", "verify",
        ),
    }
    selected = [
        name for name, keywords in groups.items()
        if any(keyword in text for keyword in keywords)
    ]
    if not selected:
        selected = ["Research Analyst", "Quality Engineer"]
    return selected[:MAX_SPECIALISTS_PER_TASK]


def parse_specialist_selection(raw: str) -> list[str]:
    """Accept only known specialist names; ignore arbitrary model-supplied values."""
    candidates: list[str] = []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return []
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
    if isinstance(payload, dict) and isinstance(payload.get("specialists"), list):
        allowed = {item["name"] for item in SPECIALISTS}
        candidates = [
            item for item in payload["specialists"]
            if isinstance(item, str) and item in allowed
        ]
    # Keep order and remove duplicates.
    return list(dict.fromkeys(candidates))[:MAX_SPECIALISTS_PER_TASK]


def run_specialist(
    client: OpenAI,
    reservation: dict[str, Any],
    specialist: dict[str, Any],
    message: str,
) -> tuple[str, str]:
    system_prompt = (
        "You are one specialist in a multi-agent AI team. "
        "Answer in Persian (Dari) unless the user asks for another language. "
        "Work only from your assigned professional perspective. "
        "Separate facts from assumptions, state uncertainty, and never claim external actions. "
        "Do not invent sources, citations, file access, browsing, or test execution. "
        f"Your specialist name is {specialist['name']}. "
        f"Your remit: {specialist['role']} "
        + " ".join(specialist["instructions"])
    )
    answer = call_free_model(
        client,
        reservation,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": message},
        ],
        max_tokens=700,
    )
    return specialist["name"], answer


def run_code_managed_team(
    client: OpenAI,
    reservation: dict[str, Any],
    message: str,
) -> tuple[str, list[str]]:
    """Manager routes deterministically in code; specialists use ordinary text completions."""
    # Route tasks deterministically in application code. This avoids spending a
    # model call on JSON-only routing, which some free endpoints return without text.
    selected_names = heuristic_specialist_selection(message)

    specialist_by_name = {item["name"]: item for item in SPECIALISTS}
    selected = [specialist_by_name[name] for name in selected_names]

    results: dict[str, str] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=min(3, len(selected))) as executor:
        futures = {
            executor.submit(run_specialist, client, reservation, item, message): item["name"]
            for item in selected
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                result_name, answer = future.result()
                results[result_name] = answer
            except Exception as exc:
                logger.warning("Specialist %s failed (%s).", name, type(exc).__name__)
                errors.append(name)

    if not results:
        raise RuntimeError("No specialist returned a usable answer.")

    ordered_results = [
        {"name": name, "answer": results[name]}
        for name in selected_names if name in results
    ]
    synthesis_prompt = (
        "You are the Central Manager of a five-specialist AI team. "
        "Synthesize the specialist reports into one useful answer in Persian (Dari), "
        "unless the user requested another language. "
        "Do not invent facts or citations. Resolve disagreements explicitly; label "
        "uncertainty and missing evidence. Give practical next steps when useful. "
        "Do not claim browsing, code execution, file changes, or external actions. "
        "Be direct and avoid repeating the same point."
    )
    synthesis_user = (
        "Original user task:\n" + message + "\n\n"
        "Specialist reports:\n" + json.dumps(ordered_results, ensure_ascii=False)
    )
    final_answer = call_free_model(
        client,
        reservation,
        [
            {"role": "system", "content": synthesis_prompt},
            {"role": "user", "content": synthesis_user},
        ],
        max_tokens=1600,
    )
    if errors:
        final_answer += (
            "\n\nیادداشت اجرا: پاسخ متخصصان زیر در این نوبت در دسترس نبود: "
            + "، ".join(errors)
        )
    return final_answer, [item["name"] for item in selected if item["name"] in results]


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


class DevicePollRequest(BaseModel):
    flow_id: str = Field(min_length=16, max_length=128)


app = FastAPI(
    title=APP_NAME,
    version="0.2.0",
    description="A cloud-hosted multi-agent team using code-managed delegation and OpenRouter free models.",
)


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
        "budget_notice": "This approval only opens an app session. Model requests use OpenRouter Free; no Pollinations model is called by this app.",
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
            "expires_at": time.time() + expires_in,
        }

    return {
        "status": "authorized",
        "session_token": local_session_token,
        "expires_in": expires_in,
        "provider": "App session (Pollinations authorization)",
    }


@app.get("/api/auth/session")
def check_local_session(authorization: Optional[str] = Header(default=None)) -> dict:
    session = active_session(session_token_from_header(authorization))
    return {
        "authenticated": bool(session),
        "expires_at": int(session["expires_at"]) if session else None,
        "provider": "App session" if session else None,
    }


@app.post("/api/auth/logout")
def logout_local_session(authorization: Optional[str] = Header(default=None)) -> dict:
    supplied = session_token_from_header(authorization)
    with auth_lock:
        removed = authorized_sessions.pop(supplied, None) is not None if supplied else False
    return {"logged_out": removed}


@app.get("/api/free-models")
def api_free_models() -> dict:
    configured = bool(OPENROUTER_API_KEY)
    return {
        "provider": "OpenRouter",
        "model": OPENROUTER_MODEL,
        "provider_configured": configured,
        "count": 1 if configured else 0,
        "models": [OPENROUTER_MODEL] if configured else [],
        "selection_policy": (
            "Uses the OpenRouter free-only router. The app never sends a paid model ID "
            "or configures paid fallbacks."
        ),
        "delegation": "Code-managed routing; model tool calling is not required.",
        "internal_daily_request_limit": OPENROUTER_DAILY_CALL_LIMIT,
        "internal_per_minute_request_limit": OPENROUTER_CALLS_PER_MINUTE_LIMIT,
        "max_model_requests_per_task": MAX_MODEL_CALLS_PER_TASK,
        "paid_fallbacks_enabled": False,
    }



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
<p>برای ورود امن به رابط تیم، حساب Pollinations را تأیید کن. فراخوانی مدل‌ها از مسیر OpenRouter Free انجام می‌شود؛ کلید OpenRouter فقط در تنظیمات محرمانهٔ سرور نگهداری می‌شود و در مرورگر یا PowerShell وارد نمی‌شود.</p>
<div id="signin">
  <div class="status" id="auth-status">وضعیت اتصال: هنوز وارد نشده‌ای.</div>
  <button id="connect">تأیید ورود امن به تیم</button>
  <button id="logout" class="secondary" hidden>قطع اتصال</button>
  <div id="device-info"></div>
  <p class="small">تأیید Pollinations فقط برای بازکردن نشست برنامه است؛ این برنامه کلید Pollinations را نگهداری یا برای تولید پاسخ استفاده نمی‌کند. مدل‌ها از مسیر رایگان OpenRouter Free انتخاب می‌شوند و هیچ شناسهٔ مدل پولی یا جایگزین پولی به درخواست افزوده نمی‌شود.</p>
</div>
<p id="model-status" class="small">در حال بررسی پیکربندی OpenRouter Free...</p>
<label for="message"><strong>درخواست خود را بنویس</strong></label>
<textarea id="message" placeholder="مثلاً: برای ساخت یک برنامهٔ امن، معماری، کد و مراحل آزمایش را طراحی کن." disabled></textarea>
<button id="send" disabled>ارسال به مدیر مرکزی</button>
<div id="answer">پاسخ تیم اینجا نمایش داده می‌شود.</div>
<p class="small">کلید OpenRouter فقط در متغیر محرمانهٔ Render نگهداری می‌شود. کلید Pollinations پس از تأیید ورود دور انداخته می‌شود. توکن نشست فقط در sessionStorage مرورگر ذخیره می‌شود. سقف داخلی برنامه ۴۵ درخواست مدل در روز UTC است؛ محدودیت ارائه‌دهنده نیز جداگانه اعمال می‌شود.</p>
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
let providerConfigured=false;

function setConnected(value){
  authStatus.textContent=value?'وضعیت ورود: نشست برنامه فعال است.':'وضعیت ورود: هنوز وارد نشده‌ای.';
  messageBox.disabled=!value||!providerConfigured;
  sendButton.disabled=!value||!providerConfigured;
  logoutButton.hidden=!value;
  connectButton.hidden=value;
}
async function refreshModels(){
  try{
    const response=await fetch('/api/free-models',{cache:'no-store'});
    const data=await response.json();
    providerConfigured=Boolean(data.provider_configured);
    freeModelCount=Number(data.count||0);
    modelStatus.textContent=providerConfigured
      ? 'OpenRouter Free تنظیم شده است. واگذاری کار بین متخصصان در کد برنامه انجام می‌شود؛ سقف داخلی ۴۵ درخواست مدل در روز و ۱۸ درخواست در دقیقه است.'
      : 'کلید OpenRouter در سرور تنظیم نشده است. مدیر سرویس باید OPENROUTER_API_KEY را در Render اضافه کند؛ تا آن زمان هیچ درخواست مدلی ارسال نمی‌شود.';
  }catch(e){
    modelStatus.textContent='وضعیت OpenRouter قابل دریافت نیست؛ بعداً دوباره بررسی کن.';
    providerConfigured=false;
    freeModelCount=0;
  }
  setConnected(Boolean(sessionToken));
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
        deviceInfo.textContent='ورود به برنامه تأیید شد. مدل‌ها از مسیر OpenRouter Free اجرا می‌شوند.';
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
<h2>روش اجرای فعلی تیم</h2>
<p>مدل‌گردان ثابت <code>openrouter/free</code> در OpenRouter استفاده می‌شود؛ برنامه شناسهٔ مدل پولی ارسال نمی‌کند و مدل پولی را جایگزین نمی‌کند.</p>
<p>برای فعال‌کردن اتصال، یک کلید API از حساب خود در OpenRouter بساز و آن را فقط به‌صورت متغیر محرمانه با نام <code>OPENROUTER_API_KEY</code> در Render ثبت کن. کلید را در GitHub، صفحهٔ مرورگر یا PowerShell قرار نده.</p>
<p id="provider-status" class="note">در حال بررسی پیکربندی OpenRouter Free...</p>
<div class="links">
<a href="https://openrouter.ai/settings/keys" target="_blank" rel="noopener noreferrer">ساخت کلید API در OpenRouter</a> ·
<a href="https://openrouter.ai/collections/free-models" target="_blank" rel="noopener noreferrer">فهرست مدل‌های رایگان</a> ·
<a href="https://openrouter.ai/docs" target="_blank" rel="noopener noreferrer">مستندات رسمی OpenRouter</a>
</div>
<p class="small">این برنامه حداکثر ۴۵ درخواست مدل در روز UTC و حداکثر ۵ درخواست برای هر وظیفه رزرو می‌کند. پلن رایگان OpenRouter نیز سقف و محدودیت نرخ خود را جداگانه اعمال می‌کند. نشست ورود برنامه در حافظهٔ Render نگهداری می‌شود و پس از راه‌اندازی دوباره باید دوباره وارد شوی.</p>
</section>
<section class="grid">""" + items + """</section>
<footer>پلن رایگان، دسترسی از کشور، محدودیت نرخ و قیمت‌ها ممکن است تغییر کنند. پیش از استفاده، مستندات رسمی ارائه‌دهنده را بررسی کن. داشتن چند مخزن به معنای داشتن چند منبع مستقل یا چند برابر شدن سهمیه نیست.</footer>
</main>
<script>
fetch('/api/free-models').then(async response=>{
 const data=await response.json();
 if(!response.ok) throw new Error('Model catalog unavailable');
 const count=Number(data.count||0);
 document.getElementById('provider-status').textContent=data.provider_configured
  ? 'OpenRouter Free پیکربندی شده است. واگذاری به متخصصان در کد برنامه انجام می‌شود و به قابلیت Tool Calling مدل نیاز نیست.'
  : 'OPENROUTER_API_KEY در Render تنظیم نشده است؛ تا زمان ثبت کلید، هیچ درخواست مدلی ارسال نمی‌شود.';
}).catch(()=>{document.getElementById('provider-status').textContent='فهرست مدل‌های زنده قابل دریافت نیست؛ بعداً دوباره بررسی کن.';});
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
        "version": "0.3.0",
        "chat_authentication": "Pollinations device authorization used only for app-session sign-in",
        "model_provider": "OpenRouter Free",
        "model_route": OPENROUTER_MODEL,
        "openrouter_key_configured": bool(OPENROUTER_API_KEY),
        "delegation": "code-managed; no model tool-calling requirement",
        "session_storage": "in-memory; sign in again after service restart or sleep",
        "internal_daily_request_limit": OPENROUTER_DAILY_CALL_LIMIT,
        "internal_per_minute_request_limit": OPENROUTER_CALLS_PER_MINUTE_LIMIT,
        "paid_model_ids_sent": False,
        "paid_provider_fallbacks_enabled": False,
        "legacy_api_token_configured": bool(API_TOKEN),
    }



@app.get("/api/providers/status")
def providers_status(authorization: Optional[str] = Header(default=None)) -> dict:
    require_auth(authorization)
    with quota_lock:
        _reset_quota_day_locked()
        used = quota_used
        reserved = quota_reserved
    return {
        "provider": "OpenRouter Free",
        "model_route": OPENROUTER_MODEL,
        "configured": bool(OPENROUTER_API_KEY),
        "delegation": "code-managed",
        "tool_calling_required": False,
        "daily_internal_request_limit": OPENROUTER_DAILY_CALL_LIMIT,
        "per_minute_internal_request_limit": OPENROUTER_CALLS_PER_MINUTE_LIMIT,
        "requests_used_today": used,
        "requests_reserved": reserved,
        "paid_fallbacks_enabled": False,
        "session_storage": "in-memory; sign in again after service restart or sleep",
    }


@app.get("/api/agents")
def agents(authorization: Optional[str] = Header(default=None)) -> dict:
    require_auth(authorization)
    return {
        "manager": "Central Manager",
        "mode": "code-managed",
        "specialists": [
            {"name": item["name"], "role": item["role"]} for item in SPECIALISTS
        ],
    }


@app.post("/api/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    authorization: Optional[str] = Header(default=None),
) -> ChatResponse:
    require_auth(authorization)

    if not chat_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Another team task is running. Try again shortly.",
        )

    reservation: Optional[dict[str, Any]] = None
    try:
        client = build_openrouter_client()
        reservation = reserve_task_budget()
        answer, used_specialists = run_code_managed_team(
            client,
            reservation,
            request.message,
        )
        return ChatResponse(
            answer=answer,
            team="Central Manager (code-managed orchestration)",
            specialists=used_specialists,
            providers_available=[f"OpenRouter Free: {OPENROUTER_MODEL}"],
        )
    except HTTPException:
        raise
    except RateLimitError:
        raise HTTPException(
            status_code=429,
            detail="OpenRouter free-tier rate limit was reached. No paid model fallback was attempted.",
        ) from None
    except APIConnectionError:
        raise HTTPException(
            status_code=502,
            detail="Could not connect to OpenRouter. No paid provider fallback was attempted.",
        ) from None
    except APIError as exc:
        logger.warning("OpenRouter request failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="OpenRouter Free rejected or failed the request. No paid model fallback was attempted.",
        ) from None
    except Exception as exc:
        logger.error("Team execution failed (%s). API credentials are not logged.", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="Team execution failed. No paid model or provider fallback was attempted.",
        ) from None
    finally:
        release_unused_task_slots(reservation)
        chat_lock.release()
