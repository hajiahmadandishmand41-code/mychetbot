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
<p><a href="/providers">مشاهده فهرست ۸ مخزن راهنمای API رایگان</a></p>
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
کلیدهایی که در فایل‌های عمومی GitHub پیدا می‌شوند ممکن است افشاشده، مسدودشده یا متعلق به دیگران باشند. این سامانه آن‌ها را جمع‌آوری یا استفاده نمی‌کند. برای هر ارائه‌دهنده، حساب خودت را بساز و کلید شخصی را فقط در Environment سرویس Render وارد کن.
</section>
<section class="grid">""" + items + """</section>
<footer>پلن رایگان، دسترسی از کشور، محدودیت نرخ و قیمت‌ها ممکن است تغییر کنند. پیش از استفاده، مستندات رسمی ارائه‌دهنده را بررسی کن. داشتن چند مخزن به معنای داشتن چند منبع مستقل یا چند برابر شدن سهمیه نیست.</footer>
</main></body></html>"""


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
