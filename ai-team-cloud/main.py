import logging
import os
import secrets
import threading
from typing import Optional

from agno.agent import Agent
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

chat_lock = threading.Lock()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)


class ChatResponse(BaseModel):
    answer: str
    team: str
    specialists: list[str]
    provider_path: list[str]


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


def make_primary_model() -> OpenRouter:
    return OpenRouter(
        id=OPENROUTER_MODEL,
        api_key=OPENROUTER_API_KEY,
        max_tokens=1200,
    )


def make_fallback_models() -> list:
    if not GROQ_API_KEY:
        return []
    from agno.models.groq import Groq

    return [Groq(id=GROQ_MODEL, api_key=GROQ_API_KEY)]


def build_team() -> Optional[Team]:
    if not OPENROUTER_API_KEY:
        return None

    fallback_models = make_fallback_models()
    members = []

    for specialist in SPECIALISTS:
        members.append(
            Agent(
                name=specialist["name"],
                role=specialist["role"],
                model=make_primary_model(),
                fallback_models=make_fallback_models(),
                instructions=specialist["instructions"],
                markdown=True,
            )
        )

    return Team(
        name="Central Manager",
        mode=TeamMode.coordinate,
        model=make_primary_model(),
        fallback_models=fallback_models,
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
        ],
        markdown=True,
        show_members_responses=False,
    )


team = build_team()

app = FastAPI(
    title=APP_NAME,
    version="0.1.0",
    description="A protected, cloud-hosted Agno team with five specialist agents.",
)


def require_auth(authorization: Optional[str]) -> None:
    if not API_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Server setup incomplete: set API_TOKEN in the hosting dashboard.",
        )

    expected = f"Bearer {API_TOKEN}"
    if authorization is None or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing access token.")


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Team Cloud</title>
<style>
*{box-sizing:border-box}
body{font-family:Tahoma,Arial,sans-serif;background:#f3f5f7;color:#18212b;margin:0;padding:24px;line-height:1.9}
main{max-width:850px;margin:30px auto;background:#fff;border:1px solid #e2e7eb;border-radius:18px;padding:24px}
h1{font-size:24px;margin-top:0;color:#176b48}
p{color:#52606d}
textarea,input{width:100%;font:inherit;padding:12px;border:1px solid #cbd5df;border-radius:10px;margin:8px 0}
textarea{min-height:140px;resize:vertical}
button{background:#176b48;color:white;border:0;padding:12px 22px;border-radius:10px;font:inherit;cursor:pointer}
#answer{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:20px;background:#f7f9fa;padding:18px;border-radius:10px;min-height:80px}
.small{font-size:12px;color:#64748b}
</style>
</head>
<body>
<main>
<h1>مدیر مرکزی تیم هوش مصنوعی</h1>
<p>یک درخواست بنویس. مدیر مرکزی در صورت نیاز از پنج متخصص کمک می‌گیرد.</p>
<label>کلید دسترسی سرور (API_TOKEN)</label>
<input id="token" type="password" autocomplete="off" placeholder="کلید دسترسی را از مدیر سرور دریافت کن">
<label>درخواست تو</label>
<textarea id="message" placeholder="مثلاً: برای ساخت یک وب‌سایت امن، معماری و مراحل اجرا را طراحی کن."></textarea>
<button id="send">ارسال به مدیر مرکزی</button>
<div id="answer">پاسخ اینجا نمایش داده می‌شود.</div>
<p class="small">این نسخه فعلاً ابزار اجرای فرمان، تغییر فایل یا دسترسی به حساب‌های خارجی ندارد.</p>
</main>
<script>
const send=document.getElementById('send');
send.addEventListener('click',async()=>{
 const token=document.getElementById('token').value.trim();
 const message=document.getElementById('message').value.trim();
 const answer=document.getElementById('answer');
 if(!token||!message){answer.textContent='کلید دسترسی و متن درخواست لازم است.';return;}
 send.disabled=true; answer.textContent='در حال اجرای تیم... ممکن است مدل رایگان کمی تأخیر داشته باشد.';
 try{
  const response=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+token},body:JSON.stringify({message})});
  const data=await response.json();
  if(!response.ok) throw new Error(data.detail||('HTTP '+response.status));
  answer.textContent=data.answer;
 }catch(error){answer.textContent='خطا: '+error.message;}
 finally{send.disabled=false;}
});
</script>
</body>
</html>"""


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "ai-team-cloud",
        "version": "0.1.0",
        "openrouter_configured": bool(OPENROUTER_API_KEY),
        "groq_fallback_configured": bool(GROQ_API_KEY),
        "api_token_configured": bool(API_TOKEN),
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
    require_auth(authorization)

    if team is None:
        raise HTTPException(
            status_code=503,
            detail="No model provider is configured. Set OPENROUTER_API_KEY in the hosting dashboard.",
        )

    if not chat_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Another team task is running. Try again shortly.",
        )

    try:
        result = team.run(request.message)
        content = getattr(result, "content", None)
        if content is None or not str(content).strip():
            raise HTTPException(
                status_code=502,
                detail="The model returned an empty response. Check provider limits and server logs.",
            )

        provider_path = ["OpenRouter"]
        if GROQ_API_KEY:
            provider_path.append("Groq (fallback enabled)")

        return ChatResponse(
            answer=str(content),
            team="Central Manager",
            specialists=[item["name"] for item in SPECIALISTS],
            provider_path=provider_path,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Team execution failed. Provider secrets are not logged by this application.")
        raise HTTPException(
            status_code=502,
            detail="Team execution failed. Check the service logs; secret values are not returned.",
        ) from None
    finally:
        chat_lock.release()
