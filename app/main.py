"""Сервер: веб-чат, WhatsApp (Meta Cloud API или Twilio) и панель ресторана."""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import Counter, defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from xml.sax.saxutils import escape

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

load_dotenv()

from . import llm, quick, voice                       # noqa: E402
from .dialog import Bot, new_state                # noqa: E402
from .menu import ITEMS                           # noqa: E402
from .planner import CUISINE_NAME                # noqa: E402
from .schedule import now_local                   # noqa: E402
from .store import STATUSES, Store, guest_code    # noqa: E402

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)      # в адресах Twilio есть идентификатор аккаунта
log = logging.getLogger("bot")
STATIC = Path(__file__).resolve().parent.parent / "static"
MAX_AUDIO = 10 * 1024 * 1024
store: Store = None
locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
hits: dict[str, deque] = defaultdict(deque)


@asynccontextmanager
async def lifespan(_):
    global store
    store = store or Store()
    warm = asyncio.create_task(llm.warm_up()) if llm.enabled() else None    # ссылка нужна, чтобы задачу не удалил сборщик мусора
    hook = asyncio.create_task(d360_register()) if os.getenv("D360_API_KEY") else None
    yield
    for task in (warm, hook):
        if task:
            task.cancel()


app = FastAPI(title="MK Family AI-гид", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


FORGET = r"удали\w* (все )?(мои|свои) данные|деректерімді (жой|өшір)"


async def reply(user: str, text: str) -> str:
    """Одно сообщение гостя: понять, ответить, сохранить."""
    guest = guest_code(user)
    async with locks[guest]:            # сообщения одного гостя обрабатываем строго по очереди
        if re.search(FORGET, text.lower()):
            store.forget(guest)
            return "Готово, данные этого чата удалены. / Дайын, осы чаттың деректері жойылды."
        state, last = store.session(guest)
        parsed = await llm.understand(text[:1000], last)
        bot = Bot(state or new_state(), now_local())
        answer = bot.handle(text, parsed)
        for e in bot.events:
            kind = e.pop("kind")
            if kind == "order":
                answer = answer.replace("{order_no}", store.add_order(guest, e))
            else:
                store.add_event(guest, kind, e)
        store.save(guest, bot.s, answer)
        return answer


def limit(key: str, per_minute=30):
    q, now = hits[key], time.monotonic()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= per_minute:
        raise HTTPException(429, "Слишком много сообщений, подождите минуту")
    q.append(now)


# ------------------------------------------------------------------ веб-чат
class ChatIn(BaseModel):
    session: str = Field(min_length=8, max_length=64)
    text: str = Field(max_length=1000)


@app.get("/")
def index():
    return FileResponse(STATIC / "chat.html")


@app.get("/privacy")
def privacy():
    return FileResponse(STATIC / "privacy.html")


@app.get("/health")
def health():
    return {"ok": True, "llm": llm.state["ready"], "voice": voice.enabled(), "whatsapp": meta_ready() or bool(os.getenv("TWILIO_AUTH_TOKEN") or os.getenv("D360_API_KEY"))}


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    limit("ip:" + (request.client.host if request.client else "?"), 60)
    limit("s:" + body.session)
    return {"reply": await reply("web:" + body.session, body.text), **web_view(body.session)}


def web_view(session: str) -> dict:
    """Что показать в веб-чате рядом с ответом: кнопки и корзину."""
    state, last = store.session(guest_code("web:" + session))
    try:
        return _view(state, last)
    except Exception:       # из-за кнопок ответ бота пропасть не должен
        log.exception("не собрал кнопки")
        return {"quick": [], "cart": None, "lang": state["lang"] if state else "ru"}


def _view(state: dict | None, last: str) -> dict:
    return {"quick": quick.buttons(state, last, now_local()), "cart": quick.cart(state), "lang": state["lang"] if state else "ru"}


@app.get("/api/restaurants")
def restaurants():
    return quick.restaurants(now_local())


@app.post("/api/voice")
async def chat_voice(request: Request, session: str = Form(min_length=8, max_length=64), audio: UploadFile = File()):
    limit("v:" + (request.client.host if request.client else "?"), 10)
    data = await audio.read(MAX_AUDIO + 1)
    if len(data) > MAX_AUDIO:
        raise HTTPException(413, "Слишком длинная запись")
    text = await voice.transcribe(data, audio.content_type or "audio/webm")
    if not text:
        return {"heard": None, "reply": NOT_HEARD, **web_view(session)}
    return {"heard": text, "reply": await reply("web:" + session, text), **web_view(session)}


NOT_HEARD = "Не смог разобрать голосовое. Напишите, пожалуйста, текстом. / Дауыстық хабарламаны түсінбедім, мәтінмен жазыңызшы."


# ------------------------------------------------------------------ WhatsApp (Twilio)
def valid_signature(url: str, params: dict, signature: str, token: str) -> bool:
    """Подпись Twilio: HMAC-SHA1 от адреса и отсортированных полей формы."""
    data = url + "".join(k + params[k] for k in sorted(params))
    want = base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(want, signature)


def split_message(text: str, size=1500) -> list[str]:
    """WhatsApp через Twilio принимает не больше 1600 знаков."""
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    return out + [cur] if cur else out


async def twilio_answer(form: dict) -> str:
    text = form.get("Body", "")
    if int(form.get("NumMedia") or 0) and form.get("MediaContentType0", "").startswith("audio"):
        audio = await twilio_media(form.get("MediaUrl0", ""))
        heard = await voice.transcribe(audio, form["MediaContentType0"]) if audio else None
        if not heard:
            return NOT_HEARD
        return f"🎤 «{heard}»\n\n" + await reply(form["From"], heard)
    if not text.strip():
        return "Я понимаю текст и голосовые сообщения. Напишите, что хочется поесть."
    return await reply(form["From"], text)


async def twilio_media(url: str) -> bytes | None:
    if not re.match(r"https://api\.twilio\.com/", url):
        return None
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(url, auth=(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]))
        r.raise_for_status()
        return r.content if len(r.content) <= MAX_AUDIO else None
    except (httpx.HTTPError, KeyError) as e:
        log.warning("не скачал голосовое: %s", type(e).__name__)
        return None


async def twilio_send(form: dict):
    """Отвечаем отдельным запросом: Twilio ждёт вебхук всего 15 секунд, а голос может занять больше."""
    try:
        answer = await twilio_answer(form)
    except Exception:
        log.exception("ошибка обработки сообщения")
        answer = "Произошла ошибка, попробуйте ещё раз через минуту."
    sid = os.environ["TWILIO_ACCOUNT_SID"]
    async with httpx.AsyncClient(timeout=20) as c:
        for part in split_message(answer):
            r = await c.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                             auth=(sid, os.environ["TWILIO_AUTH_TOKEN"]),
                             data={"From": form.get("To", os.getenv("TWILIO_WHATSAPP_FROM", "")), "To": form["From"], "Body": part})
            if r.status_code >= 400:
                log.error("Twilio не принял ответ: %s %s", r.status_code, r.text[:200])


@app.post("/twilio")
async def twilio(request: Request, tasks: BackgroundTasks):
    token = os.getenv("TWILIO_AUTH_TOKEN")
    if not token:
        raise HTTPException(503, "WhatsApp не настроен")
    form = {k: str(v) for k, v in (await request.form()).items()}
    base = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/") or str(request.base_url).rstrip("/")
    if not valid_signature(base + "/twilio", form, request.headers.get("X-Twilio-Signature", ""), token):
        raise HTTPException(403, "Неверная подпись")
    empty = Response("<Response/>", media_type="application/xml")
    if not form.get("From") or not store.first_time(form.get("MessageSid") or secrets.token_hex(8)):
        return empty
    if os.getenv("TWILIO_ACCOUNT_SID"):
        tasks.add_task(twilio_send, form)
        return empty
    parts = split_message(await twilio_answer(form))
    return Response("<Response>" + "".join(f"<Message>{escape(x)}</Message>" for x in parts) + "</Response>", media_type="application/xml")


# ------------------------------------------------------------------ WhatsApp (Meta Cloud API)
GRAPH = "https://graph.facebook.com/" + (os.getenv("META_API_VERSION") or "v23.0")


wa = Counter()              # счётчики для диагностики: без номеров и текстов
wa_error = {}               # последняя ошибка отправки


def meta_ready() -> bool:
    return all(os.getenv(k) for k in ("META_TOKEN", "META_PHONE_ID", "META_APP_SECRET", "META_VERIFY_TOKEN"))


def meta_auth() -> dict:
    return {"Authorization": "Bearer " + os.environ["META_TOKEN"]}


@app.get("/whatsapp")
def meta_verify(request: Request):
    """Meta один раз проверяет адрес: нужно вернуть её число, если совпал наш секрет."""
    q, want = request.query_params, os.getenv("META_VERIFY_TOKEN")
    if want and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", "").encode(), want.encode()):
        return Response(q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(403, "Неверный проверочный код")


@app.post("/whatsapp")
async def meta_webhook(request: Request, tasks: BackgroundTasks):
    if not meta_ready():
        raise HTTPException(503, "WhatsApp не настроен")
    raw = await request.body()
    wa["запросов от Meta"] += 1
    want = "sha256=" + hmac.new(os.environ["META_APP_SECRET"].encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want.encode(), request.headers.get("X-Hub-Signature-256", "").encode()):
        wa["неверная подпись"] += 1
        raise HTTPException(403, "Неверная подпись")
    for entry in json.loads(raw).get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if value.get("metadata", {}).get("phone_number_id") != os.environ["META_PHONE_ID"]:
                wa["другой номер"] += 1
                continue
            for st in value.get("statuses", []):        # что стало с нашим ответом
                wa["статус " + str(st.get("status"))] += 1
                for e in st.get("errors", []):
                    wa_error.update(status="не доставлено", code=e.get("code"),
                                    message=(str(e.get("title")) + ". " + str((e.get("error_data") or {}).get("details", "")))[:300])
            for m in value.get("messages", []):         # статусы доставки сюда не попадают
                if m.get("from") and store.first_time(m["id"]):
                    wa["сообщений"] += 1
                    tasks.add_task(meta_handle, m)
    return {"ok": True}         # отвечаем сразу, иначе Meta пришлёт сообщение повторно


NOT_IN_LIST = 131030        # «номера нет в списке получателей»


async def meta_send(c: httpx.AsyncClient, to: str, text: str) -> tuple[httpx.Response, dict]:
    r = await c.post(f"{GRAPH}/{os.environ['META_PHONE_ID']}/messages", headers=meta_auth(),
                     json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}})
    bad = r.status_code >= 400 and "json" in r.headers.get("content-type", "")
    return r, (r.json().get("error", {}) if bad else {})


async def meta_handle(m: dict):
    try:
        user = "whatsapp:+" + m["from"]
        if m.get("type") == "text":
            answer = await reply(user, m["text"]["body"])
        elif m.get("type") == "audio":
            audio = await meta_media(m["audio"]["id"])
            heard = await voice.transcribe(audio, m["audio"].get("mime_type", "audio/ogg")) if audio else None
            answer = f"🎤 «{heard}»\n\n" + await reply(user, heard) if heard else NOT_HEARD
        elif m.get("type") in ("reaction", "system", "unsupported"):
            return
        else:
            answer = "Я понимаю текст и голосовые сообщения. Напишите, что хочется поесть."
    except Exception:
        log.exception("ошибка обработки сообщения")
        answer = "Произошла ошибка, попробуйте ещё раз через минуту."
    to = m["from"]
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            for part in split_message(answer):
                r, err = await meta_send(c, to, part)
                if err.get("code") == NOT_IN_LIST and re.fullmatch(r"7\d{10}", to):
                    to = "78" + to[1:]      # тестовый номер Meta хранит казахстанских получателей как 78…
                    r, err = await meta_send(c, to, part)
                    wa["повтор с 78"] += 1
                wa["отправлено" if r.status_code < 400 else "ошибок отправки"] += 1
                if r.status_code >= 400:
                    wa_error.update(status=r.status_code, code=err.get("code"), message=err.get("message", "")[:200])
                    log.error("Meta не приняла ответ: %s код %s %s", r.status_code, err.get("code"), err.get("message", "")[:200])
                    return
    except (httpx.HTTPError, ValueError) as e:
        log.error("не отправил ответ через Meta: %s", type(e).__name__)


async def meta_media(media_id: str) -> bytes | None:
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            info = await c.get(f"{GRAPH}/{media_id}", headers=meta_auth())
            info.raise_for_status()
            url = info.json()["url"]
            if not re.match(r"https://([\w-]+\.)*(fbsbx|facebook|fbcdn|whatsapp)\.(com|net)/", url):
                return None         # токен отправляем только на адреса Meta
            r = await c.get(url, headers=meta_auth())
        r.raise_for_status()
        return r.content if len(r.content) <= MAX_AUDIO else None
    except (httpx.HTTPError, KeyError, ValueError) as e:
        log.warning("не скачал голосовое: %s", type(e).__name__)
        return None


# ------------------------------------------------------------------ WhatsApp (песочница 360dialog, официального партнёра Meta)
D360 = "https://waba-sandbox.360dialog.io/v1"
d360_stat = Counter()       # песочница даёт всего 25 ответов, поэтому считаем их


def d360_auth() -> dict:
    return {"D360-API-KEY": os.environ["D360_API_KEY"]}


def d360_secret() -> str:
    """Песочница не подписывает запросы, поэтому секрет стоит в самом адресе вебхука."""
    return hmac.new(os.environ["D360_API_KEY"].encode(), b"webhook", hashlib.sha256).hexdigest()[:40]


async def d360_register():
    """При запуске сообщаем песочнице, куда присылать сообщения."""
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN")
    base = (os.getenv("PUBLIC_URL") or (f"https://{domain}" if domain else "") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not base:
        d360_stat["нет публичного адреса"] += 1
        return
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{D360}/configs/webhook", headers=d360_auth(), json={"url": f"{base}/d360/{d360_secret()}"})
        d360_stat[f"вебхук: ответ {r.status_code}"] += 1
    except httpx.HTTPError as e:
        d360_stat[f"вебхук: {type(e).__name__}"] += 1


@app.post("/d360/{secret}")
async def d360_webhook(secret: str, request: Request, tasks: BackgroundTasks):
    if not os.getenv("D360_API_KEY") or not hmac.compare_digest(secret.encode(), d360_secret().encode()):
        raise HTTPException(403, "Неверный адрес")
    try:
        body = json.loads(await request.body())
    except ValueError:
        raise HTTPException(400, "Нужен JSON")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for st in value.get("statuses", []):
                d360_stat["статус " + str(st.get("status"))] += 1
            for m in value.get("messages", []):
                if (m.get("from") or m.get("from_user_id")) and store.first_time(m["id"]):
                    d360_stat["сообщений"] += 1
                    tasks.add_task(d360_handle, m)
    return {"ok": True}


async def d360_handle(m: dict):
    # номер телефона или, если гость его скрыл, код пользователя
    to = {"to": m["from"]} if m.get("from") else {"recipient": m["from_user_id"]}
    if m.get("type") != "text":
        if m.get("type") in ("reaction", "system", "unsupported"):
            return
        answer = "Здесь я понимаю только текст. Напишите, что хочется поесть."
    else:
        try:
            answer = await reply("whatsapp:+" + next(iter(to.values())), m["text"]["body"])
        except Exception:
            log.exception("ошибка обработки сообщения")
            answer = "Произошла ошибка, попробуйте ещё раз через минуту."
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            for part in split_message(answer, 4000):
                r = await c.post(f"{D360}/messages", headers=d360_auth(),
                                 json={"messaging_product": "whatsapp", "recipient_type": "individual", **to, "type": "text", "text": {"body": part}})
                d360_stat[f"ответ бота: {r.status_code}"] += 1
    except httpx.HTTPError as e:
        d360_stat[f"ответ бота: {type(e).__name__}"] += 1


# ------------------------------------------------------------------ панель ресторана
basic = HTTPBasic()


def manager(c: HTTPBasicCredentials = Depends(basic)):
    pwd = os.getenv("PANEL_PASSWORD")
    if not pwd:
        raise HTTPException(503, "Задайте PANEL_PASSWORD")
    ok = secrets.compare_digest(c.username.encode(), b"manager") & secrets.compare_digest(c.password.encode(), pwd.encode())
    if not ok:
        raise HTTPException(401, "Неверный логин или пароль", headers={"WWW-Authenticate": "Basic"})


@app.get("/panel", dependencies=[Depends(manager)])
def panel():
    return FileResponse(STATIC / "panel.html")


@app.get("/api/panel", dependencies=[Depends(manager)])
def panel_data():
    orders = store.orders()
    for o in orders:
        o["number"] = f"MK-{o['id']:04d}"
        o["items"] = [{"restaurant": ITEMS[k].restaurant, "name": ITEMS[k].title, "portion": ITEMS[k].portion, "qty": q,
                       "sum": ITEMS[k].price * q} for k, q in o.pop("cart").items()]
        o["restaurants"] = list(dict.fromkeys(i["restaurant"] for i in o["items"]))
    ev = store.events()
    wishes = Counter()
    for e in ev:
        if e["kind"] == "search":
            w = e.get("dish") or (CUISINE_NAME[e["cuisine"]][0] if e.get("cuisine") else None) or e.get("restaurant")
            if w:
                wishes[w] += 1
    missed = Counter(e["text"].lower() for e in ev if e["kind"] == "not_found" and e.get("text"))
    return {"orders": orders, "statuses": STATUSES, "popular": wishes.most_common(12), "not_found": missed.most_common(12),
            "questions": [{"text": e["text"], "at": e["at"], "guest": e["guest"]} for e in ev if e["kind"] == "operator"][:20]}


@app.get("/api/whatsapp/{account_id}", dependencies=[Depends(manager)])
async def whatsapp_check(account_id: int):
    """Видит ли Meta наш номер и привязано ли приложение к аккаунту WhatsApp."""
    return {"счётчики": wa, "последняя ошибка": wa_error, "номер": await graph("GET", os.getenv("META_PHONE_ID", "")),
            "привязка": await graph("GET", f"{account_id}/subscribed_apps"),
            "состояние": await graph("GET", os.getenv("META_PHONE_ID", "") + "?fields=health_status,status,account_mode"),
            "аккаунт": await graph("GET", f"{account_id}?fields=health_status,account_review_status,business_verification_status,country")}


@app.get("/api/llm", dependencies=[Depends(manager)])
def llm_status():
    """Подключилась ли модель. Ключ не показываем."""
    return {"provider": llm.provider(), "ready": llm.state["ready"], "model": llm.state["model"], "error": llm.state["error"]}


@app.get("/api/d360", dependencies=[Depends(manager)])
def d360_check():
    return d360_stat


@app.post("/api/whatsapp/{account_id}", dependencies=[Depends(manager)])
async def whatsapp_subscribe(account_id: int):
    """Привязать приложение к аккаунту: без этого Meta не присылает входящие сообщения."""
    return await graph("POST", f"{account_id}/subscribed_apps")


async def graph(method: str, path: str) -> dict:
    if not meta_ready():
        raise HTTPException(503, "WhatsApp не настроен")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.request(method, f"{GRAPH}/{path}", headers=meta_auth())
        return {"status": r.status_code, "body": r.json()}
    except (httpx.HTTPError, ValueError) as e:
        return {"status": 0, "body": type(e).__name__}


class StatusIn(BaseModel):
    status: str


@app.post("/api/panel/orders/{order_id}", dependencies=[Depends(manager)])
def panel_status(order_id: int, body: StatusIn):
    if body.status not in STATUSES or not store.set_status(order_id, body.status):
        raise HTTPException(404, "Нет такого заказа или статуса")
    return {"ok": True}
