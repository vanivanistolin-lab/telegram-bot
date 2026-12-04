"""AI Hub Telegram bot, running via HTTPS webhook on Render."""
import asyncio
import base64
import binascii
import hashlib
import hmac
import time
import secrets
from urllib.parse import parse_qsl
from fastapi.responses import HTMLResponse
import html
import re
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import asyncpg
from fastapi import FastAPI, HTTPException, Request

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("aihub")
MODELS = json.loads((Path(__file__).parent / "aihub_models.json").read_text(encoding="utf-8"))
PROVIDERS = list(MODELS)
OWNER_ID = os.getenv("OWNER_ID", "6319356231")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://ai.starimg.ru/v1").rstrip("/")
PUBLIC_URL = os.getenv("PUBLIC_URL", os.getenv("RENDER_EXTERNAL_URL", "")).rstrip("/")
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest() if BOT_TOKEN else ""
sessions = {}
pool = None

async def load_session(chat_id):
    if pool is not None:
        row = await pool.fetchval("SELECT data FROM chat_memory WHERE chat_id=$1", chat_id)
        if row is not None:
            sessions[chat_id] = json.loads(row)
    return sessions.setdefault(chat_id, {})

async def save_session(chat_id):
    if pool is not None:
        await pool.execute("INSERT INTO chat_memory(chat_id,data) VALUES($1,$2::jsonb) ON CONFLICT(chat_id) DO UPDATE SET data=EXCLUDED.data", chat_id, json.dumps(sessions.get(chat_id, {})))

locks = {}


async def telegram(method, payload):
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN not configured")
    response = await app.state.client.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=payload, timeout=25
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError("Telegram API rejected " + method)
    return data


async def send(chat_id, text, buttons=None):
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    return await telegram("sendMessage", payload)


def keyboard_for_groups():
    return [[{"text": name, "callback_data": f"g:{idx}"}]
            for idx, name in enumerate(PROVIDERS)]


def keyboard_for_models(group_index):
    entries = MODELS[PROVIDERS[group_index]]
    return [
        [{"text": f"{model} (×{cost})", "callback_data": f"m:{group_index}:{idx}"}]
        for idx, (model, cost) in enumerate(entries)
    ] + [[{"text": "⬅️ Назад", "callback_data": "groups"}]]


async def show_groups(chat_id):
    await send(chat_id, "🧠 Выбери семейство нейросетей:", keyboard_for_groups())


async def show_start(chat_id):
    current = sessions.get(chat_id, {}).get("model", "gpt-6.2-sol")
    await send(
        chat_id,
        f"🤖 AI Hub\nТекущая модель: {current}\n\nВыбери модель или напиши сообщение.",
        [[{"text": "💬 Открыть AI Hub", "web_app": {"url": PUBLIC_URL + "/miniapp"}}], [{"text": "🧠 Выбрать модель", "callback_data": "groups"}],
         [{"text": "🗑 Новый чат", "callback_data": "new"},
          {"text": "⚙️ Настройки", "callback_data": "settings"}]]
    )


async def handle_callback(q):
    user_id = str(q.get("from", {}).get("id", ""))
    callback_id = q.get("id")
    if user_id != OWNER_ID:
        await telegram("answerCallbackQuery", {"callback_query_id": callback_id,
                                                "text": "Нет доступа", "show_alert": True})
        return
    await telegram("answerCallbackQuery", {"callback_query_id": callback_id})
    chat_id = q["message"]["chat"]["id"]
    await load_session(chat_id)
    data = q.get("data", "")
    if data == "groups":
        await show_groups(chat_id)
    elif data == "new":
        sessions.setdefault(chat_id, {}).pop("history", None)
        await save_session(chat_id)
        await send(chat_id, "✅ История текущего диалога очищена.")
    elif data == "settings":
        await send(chat_id, "⚙️ Модель: " + sessions.get(chat_id, {}).get("model", "gpt-6.2-sol")
                   + "\nAPI: AI STAR")
    elif data.startswith("g:"):
        try:
            index = int(data.split(":")[1])
            provider = PROVIDERS[index]
        except (ValueError, IndexError):
            return
        await send(chat_id, "📚 " + provider + " — выбери модель:", keyboard_for_models(index))
    elif data.startswith("m:"):
        try:
            _, i, j = data.split(":")
            model, cost = MODELS[PROVIDERS[int(i)]][int(j)]
        except (ValueError, IndexError):
            return
        session = sessions.setdefault(chat_id, {})
        session["model"] = model
        await save_session(chat_id)
        await send(chat_id, f"✅ Выбрана: {model}\nКоэффициент: ×{cost}\n\nТеперь отправь сообщение.")



async def send_formatted(chat_id, answer):
    answer_id = secrets.token_urlsafe(16)
    session = sessions.setdefault(chat_id, {})
    archive = session.setdefault("answers", {})
    archive[answer_id] = answer
    while len(archive) > 20:
        archive.pop(next(iter(archive)))
    await save_session(chat_id)
    mini_button = {"text": "📖 Открыть ответ / копировать", "web_app": {"url": PUBLIC_URL + "/miniapp?id=" + answer_id}}

    pattern = re.compile(r"(?m)^[ \t]*(\x60{3,}|~{3,})[ \t]*([^\n]*)\n(.*?)(?:^[ \t]*\1[ \t]*(?:\n|$)|\Z)", re.S | re.M)
    parts = []
    pos = 0
    codes = []
    for match in pattern.finditer(answer):
        parts.append(html.escape(answer[pos:match.start()], quote=False))
        language = match.group(2).strip().split()
        language = language[0] if language else ""
        language = language if re.fullmatch(r"[a-zA-Z0-9_+#.-]{1,32}", language) else ""
        code = match.group(3)
        codes.append(code)
        escaped = html.escape(code, quote=False)
        parts.append(f'<pre><code class="language-{language}">{escaped}</code></pre>' if language else f"<pre>{escaped}</pre>")
        pos = match.end()
    parts.append(html.escape(answer[pos:], quote=False))
    if len(answer.encode("utf-16-le")) // 2 > 4096:
        import io
        response = await app.state.client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument",
            data={"chat_id": str(chat_id), "caption": "Ответ целиком — в файле. Открой Mini App для копирования.", "reply_markup": json.dumps({"inline_keyboard": [[mini_button]]})},
            files={"document": ("answer.md", io.BytesIO(answer.encode("utf-8")), "text/markdown")},
            timeout=30
        )
        response.raise_for_status()
        return
    payload = {"chat_id": chat_id, "text": "".join(parts), "parse_mode": "HTML"}
    if len(codes) == 1 and 0 < len(codes[0].encode("utf-16-le")) // 2 <= 256:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": "📋 Скопировать код", "copy_text": {"text": codes[0]}}]]}
    if PUBLIC_URL:
        payload.setdefault("reply_markup", {"inline_keyboard": []})["inline_keyboard"].append([mini_button])
    try:
        await telegram("sendMessage", payload)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 400:
            raise
        await send(chat_id, answer)


async def reply_ai(chat_id, prompt):
    lock = locks.setdefault(chat_id, asyncio.Lock())
    async with lock:
        session = await load_session(chat_id)
        model = session.get("model", "gpt-6.2-sol")
        old = session.get("history", [])
        messages = old[-100:] + [{"role": "user", "content": prompt}]
        await telegram("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        try:
            answer = await completion(model, messages)
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Invalid completion")
            session["history"] = (messages + [{"role": "assistant", "content": answer}])[-100:]
            await save_session(chat_id)
            await send_formatted(chat_id, answer)
        except httpx.HTTPStatusError as ex:
            code = ex.response.status_code
            log.warning("AI API HTTP %s", code)
            await send(chat_id, f"⚠️ AI STAR вернул HTTP {code}. Проверь ключ, баланс и модель.")
        except (httpx.RequestError, ValueError, TypeError, KeyError, IndexError):
            log.exception("AI request failed")
            await send(chat_id, "⚠️ Не удалось получить ответ от AI STAR. Попробуй другую модель.")


async def process_update(data):
    try:
        if "callback_query" in data:
            await handle_callback(data["callback_query"])
            return
        msg = data.get("message", {})
        chat = msg.get("chat", {})
        if chat.get("type") != "private":
            return
        user_id = str(msg.get("from", {}).get("id", ""))
        chat_id = chat.get("id")
        message = msg.get("text", "")
        if not message:
            if user_id == OWNER_ID:
                await send(chat_id, "Пока поддерживаются только текстовые сообщения.")
            return
        command = message.split()[0].split("@")[0].lower()
        if command == "/id":
            await send(chat_id, f"Твой Telegram ID: {user_id}")
            return
        if user_id != OWNER_ID:
            await send(chat_id, "⛔ Доступ закрыт. Твой ID: " + user_id)
            return
        await load_session(chat_id)
        if command == "/memory":
            count = len(sessions.get(chat_id, {}).get("history", []))
            await send(chat_id, f"Память: {count}/100 сообщений. " + ("База подключена." if pool else "Временная память.") + " /new — очистить.")
        elif command in ("/start", "/help"):
            await show_start(chat_id)
        elif command == "/model":
            await show_groups(chat_id)
        elif command == "/new":
            sessions.setdefault(chat_id, {}).pop("history", None)
            await save_session(chat_id)
            await send(chat_id, "✅ Новый чат создан.")
        elif command == "/settings":
            await send(chat_id, "⚙️ Текущая модель: " + sessions.get(chat_id, {}).get("model", "gpt-6.2-sol"))
        elif message.startswith("/"):
            await send(chat_id, "Команды: /start /model /new /settings /id")
        else:
            await reply_ai(chat_id, message)
    except Exception:
        log.exception("Update handling failed")


@asynccontextmanager
async def lifespan(server):
    global pool
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        pool = await asyncpg.create_pool(database_url, min_size=1, max_size=3)
        await pool.execute("CREATE TABLE IF NOT EXISTS chat_memory (chat_id BIGINT PRIMARY KEY, data JSONB NOT NULL)")
    async with httpx.AsyncClient() as client:
        server.state.client = client
        if BOT_TOKEN and PUBLIC_URL:
            try:
                await telegram("setWebhook", {
                    "url": PUBLIC_URL + "/telegram/webhook",
                    "secret_token": WEBHOOK_SECRET,
                    "allowed_updates": ["message", "callback_query"],
                    "drop_pending_updates": False
                })
                log.info("Telegram webhook registered")
            except Exception:
                log.exception("Webhook setup failed")
        else:
            log.warning("Telegram webhook not configured: set BOT_TOKEN and PUBLIC_URL")
        yield
    if pool is not None:
        await pool.close()


app = FastAPI(lifespan=lifespan)


@app.get("/")
@app.get("/healthz")
async def health():
    return {"service": "AI Hub", "status": "active" if BOT_TOKEN and PUBLIC_URL else "configuration_required"}


@app.post("/telegram/webhook")
async def webhook(request: Request):
    if not BOT_TOKEN or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    asyncio.create_task(process_update(data))
    return {"ok": True}


@app.get("/miniapp", response_class=HTMLResponse)
async def miniapp():
    return HTMLResponse((Path(__file__).parent / "aihub_miniapp.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})



def mini_user(body):
    try:
        fields = dict(parse_qsl(body.get("initData", ""), strict_parsing=True))
        supplied = fields.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        age = time.time() - int(fields["auth_date"])
        user = json.loads(fields["user"])
        if not BOT_TOKEN or not hmac.compare_digest(supplied, expected) or not -60 <= age <= 86400 or str(user["id"]) != OWNER_ID:
            raise ValueError("Unauthorized")
        return int(user["id"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=403, detail="Unauthorized")


@app.post("/miniapp/answer")
async def miniapp_answer(request: Request):
    body = await request.json()
    chat_id = mini_user(body)
    session = await load_session(chat_id)
    answer = session.get("answers", {}).get(body.get("id"))
    if answer is None:
        raise HTTPException(status_code=404, detail="Answer unavailable")
    return {"answer": answer}



google_cache = (0, [])
async def google_models():
    global google_cache
    if not GEMINI_API_KEY:
        return []
    if time.time() - google_cache[0] < 300:
        return google_cache[1]
    try:
        entries = []
        token = None
        for _ in range(10):
            params = {"pageSize":100}
            if token:
                params["pageToken"] = token
            res = await app.state.client.get("https://generativelanguage.googleapis.com/v1beta/models",headers={"x-goog-api-key":GEMINI_API_KEY},params=params,timeout=15)
            res.raise_for_status()
            data = res.json()
            for m in data.get("models",[]):
                name = m.get("name","").removeprefix("models/")
                if name.startswith("gemini-") and "generateContent" in m.get("supportedGenerationMethods",[]) and not any(x in name for x in ("tts","audio","live","embedding")):
                    entries.append(["google:"+name,"Google API"])
            token = data.get("nextPageToken")
            if not token:
                break
        google_cache = (time.time(), entries)
        return entries
    except (httpx.HTTPError, ValueError):
        return google_cache[1]

async def completion(model, messages, attachments=None, media=None):
    if model.startswith("google:"):
        if not GEMINI_API_KEY:
            raise ValueError("Google API key missing")
        name = model.removeprefix("google:")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            raise ValueError("Invalid model")
        contents = []
        for m in messages:
            if m["role"] not in ("user", "assistant"):
                continue
            role = "model" if m["role"] == "assistant" else "user"
            part = {"text":m["content"]}
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role":role,"parts":[part]})
        for f in attachments or []:
            contents[-1]["parts"].append({"inlineData":{"mimeType":f["mime"],"data":f["data"]}})
        payload = {"contents":contents}
        if "image" in name:
            payload["generationConfig"] = {"responseModalities":["TEXT","IMAGE"]}
        else:
            payload["systemInstruction"] = {"parts":[{"text":"Format source code in fenced Markdown code blocks."}]}
        for attempt in range(6):
            response = await app.state.client.post(
                "https://generativelanguage.googleapis.com/v1beta/models/"+name+":generateContent",
                headers={"x-goog-api-key":GEMINI_API_KEY},
                json=payload,
                timeout=110)
            log.info("Google model %s returned HTTP %s",name,response.status_code)
            if response.status_code != 503 or attempt == 5:
                break
            await asyncio.sleep(2 ** attempt)
        response.raise_for_status()
        data = response.json()
        parts = data["candidates"][0]["content"]["parts"]
        if media is not None:
            for p in parts:
                img = p.get("inlineData") or p.get("inline_data") or {}
                mime = img.get("mimeType") or img.get("mime_type")
                if mime in ("image/png","image/jpeg","image/webp") and img.get("data"):
                    media.append({"mime":mime,"data":img["data"]})
        return "\n".join(p["text"] for p in parts if "text" in p and not p.get("thought")) or ("Изображение готово." if media else "")
    if not AI_API_KEY:
        raise ValueError("API key missing")
    response = await app.state.client.post(AI_BASE_URL+"/chat/completions",headers={"Authorization":"Bearer "+AI_API_KEY},json={"model":model,"messages":[{"role":"system","content":"Format source code in fenced Markdown code blocks."}]+messages,"stream":False},timeout=110)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]

@app.post("/miniapp/chat")
async def miniapp_chat(request: Request):
    body = await request.json()
    chat_id = mini_user(body)
    async with locks.setdefault(chat_id, asyncio.Lock()):
        session = await load_session(chat_id)
        action = body.get("action", "state")
        dialogs = session.setdefault("dialogs", {})
        active = session.setdefault("active_dialog", secrets.token_urlsafe(12))
        def snapshot():
            history = session.get("history", [])
            title = next((m["content"][:65] for m in history if m["role"] == "user"), "Новый чат")
            dialogs[session["active_dialog"]] = {"title":title,"history":history,"model":session.get("model","gpt-6.2-sol")}
        snapshot()
        if action == "new":
            session["active_dialog"] = secrets.token_urlsafe(12)
            session["history"] = []
        elif action == "open":
            target = body.get("dialog")
            if target not in dialogs:
                raise HTTPException(404, "Dialog not found")
            session["active_dialog"] = target
            session["history"] = dialogs[target]["history"]
            session["model"] = dialogs[target]["model"]
        elif action == "model":
            model = body.get("model")
            if model not in {m[0] for group in MODELS.values() for m in group} | {m[0] for m in await google_models()}:
                raise HTTPException(400, "Unknown model")
            session["model"] = model
            await save_session(chat_id)
        elif action == "send":
            prompt = body.get("prompt", "")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 50000:
                raise HTTPException(400, "Invalid message")
            files = body.get("attachments", [])
            model = session.get("model","gpt-6.2-sol")
            if not isinstance(files,list) or len(files)>3:
                raise HTTPException(400,"Максимум 3 файла")
            if files and not model.startswith("google:"):
                raise HTTPException(400,"Вложения доступны через Мой API Google")
            total = 0
            for f in files:
                try:
                    if f["mime"] not in ("image/png","image/jpeg","image/webp","application/pdf","text/plain","text/csv"):
                        raise ValueError()
                    total += len(base64.b64decode(f["data"],validate=True))
                    if total > 8*1024*1024:
                        raise ValueError()
                except (ValueError, KeyError, TypeError, binascii.Error):
                    raise HTTPException(400,"Неподдерживаемый файл или превышен лимит 8 МБ")
            messages = session.get("history", [])[-100:] + [{"role":"user","content":prompt,"files":[str(f.get("name","Файл"))[:150] for f in files]}]
            media = []
            try:
                answer = await completion(model, [{"role":m["role"],"content":m["content"]} for m in messages], files, media)
                if not isinstance(answer,str) or not answer.strip():
                    raise ValueError("Empty answer")
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                if code == 429:
                    raise HTTPException(429, "Лимит API исчерпан или слишком много запросов. Проверь квоту выбранной модели.")
                if code in (401, 403):
                    raise HTTPException(code, "API отклонил ключ или доступ к модели.")
                raise HTTPException(502, f"Нейросеть вернула HTTP {code}")
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                raise HTTPException(502, "Не удалось получить ответ от нейросети")
            session["history"] = (messages + [{"role":"assistant","content":answer}])[-100:]
            await save_session(chat_id)
        snapshot()
        await save_session(chat_id)
        return {"media":media if action=="send" else [],"history":session.get("history",[]),"model":session.get("model","gpt-6.2-sol"),"models":MODELS,"google_models":await google_models(),"google_configured":bool(GEMINI_API_KEY),"dialogs":[{"id":k,"title":v["title"]} for k,v in reversed(list(dialogs.items()))],"active":session["active_dialog"],"persistent":pool is not None}
