import asyncio
import base64
import hashlib
import hmac

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "TWILIO_ACCOUNT_SID", "ELEVENLABS_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("PUBLIC_URL", "https://bot.example.com")
    monkeypatch.setenv("PANEL_PASSWORD", "test-password")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "t.db")))
    main.hits.clear()
    with TestClient(main.app) as c:
        yield c


def sign(form):
    data = "https://bot.example.com/twilio" + "".join(k + form[k] for k in sorted(form))
    return base64.b64encode(hmac.new(b"test-token", data.encode(), hashlib.sha1).digest()).decode()


def test_chat_order_reaches_panel(client):
    for m in ["плов чайханский", "да", "нет", "самовывоз", "как можно скорее", "каспи", "да"]:
        r = client.post("/api/chat", json={"session": "test-session", "text": m}).json()["reply"]
    assert "MK-0001" in r
    assert client.get("/api/panel").status_code == 401
    d = client.get("/api/panel", auth=("manager", "test-password")).json()
    assert d["orders"][0]["total"] == 3390 and d["orders"][0]["items"][0]["restaurant"] == "AFSONA"
    assert client.post("/api/panel/orders/1", json={"status": "принят"}, auth=("manager", "test-password")).json()["ok"]


def test_twilio_signature_and_duplicates(client):
    form = {"From": "whatsapp:+70000000000", "To": "whatsapp:+14155238886", "Body": "Сәлем! Азиатское на двоих до 7000", "MessageSid": "SM1", "NumMedia": "0"}
    assert client.post("/twilio", data=form, headers={"X-Twilio-Signature": "bad"}).status_code == 403
    r = client.post("/twilio", data=form, headers={"X-Twilio-Signature": sign(form)})
    assert "Wok Point" in r.text
    r = client.post("/twilio", data=form, headers={"X-Twilio-Signature": sign(form)})
    assert "<Message>" not in r.text


def test_phone_is_not_stored(client, tmp_path):
    form = {"From": "whatsapp:+70000000000", "Body": "плов", "MessageSid": "SM2"}
    client.post("/twilio", data=form, headers={"X-Twilio-Signature": sign(form)})
    assert b"70000000000" not in (tmp_path / "t.db").read_bytes()


def test_long_message_split():
    parts = main.split_message("\n".join(["строка " * 10] * 60))
    assert len(parts) > 1 and all(len(p) <= 1600 for p in parts)


def test_model_answer_is_converted_and_checked(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app import llm
    from anthropic import transform_schema
    schema = str(transform_schema(llm.Extract))
    assert "anyOf" not in schema        # объединения типов усложняют схему, API может её отклонить
    empty = dict(lang="ru", flags=[], restaurant="", cuisine="none", people=0, budget=0, budget_per_person=0, spicy="none", exclude=[], allergies=[],
                 dishes=[], mode="none", zone="none", address="", payment="none", in_minutes=0, clock="", say="")
    out = llm.Extract(**{**empty, "people": 2, "restaurant": "KFC", "flags": ["kids"], "dishes": [{"text": "плов", "qty": 0, "restaurant": ""}]})
    answer = SimpleNamespace(stop_reason="end_turn", parsed_output=out)

    class Fake:
        messages = property(lambda self: self)
        def with_options(self, **_): return self
        async def parse(self, **kw):
            assert kw["output_format"] is llm.Extract
            return answer
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(llm, "_client", Fake())
    p = asyncio.run(llm.understand("плов нам с сыном, аллергия на орехи"))
    assert p.people == 2 and p.kids and p.restaurant is None and p.dishes[0].text == "плов" and p.allergies == ["орехи"]
    answer.stop_reason = "refusal"
    assert asyncio.run(llm.understand("плов на двоих пожалуйста")).people == 2      # запасной разбор по правилам


def test_render_address_is_used_for_signature(client, monkeypatch):
    monkeypatch.delenv("PUBLIC_URL")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://bot.example.com")
    form = {"From": "whatsapp:+70000000000", "Body": "плов", "MessageSid": "SM3"}
    assert client.post("/twilio", data=form, headers={"X-Twilio-Signature": sign(form)}).status_code == 200


def test_meta_webhook(client, monkeypatch):
    import json
    for k, v in dict(META_TOKEN="t", META_PHONE_ID="111", META_APP_SECRET="s", META_VERIFY_TOKEN="v").items():
        monkeypatch.setenv(k, v)
    sent = []

    class Http:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, headers, json):
            sent.append((url, json))
            return type("R", (), {"status_code": 200})()
    monkeypatch.setattr(main.httpx, "AsyncClient", Http)
    q = {"hub.mode": "subscribe", "hub.verify_token": "v", "hub.challenge": "42"}
    assert client.get("/whatsapp", params=q).text == "42"
    assert client.get("/whatsapp", params={**q, "hub.verify_token": "x"}).status_code == 403

    def push(phone_id="111", mid="m1", secret=b"s"):
        msg = {"from": "70000000000", "id": mid, "type": "text", "text": {"body": "Азиатское на двоих до 7000"}}
        raw = json.dumps({"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": phone_id}, "messages": [msg]}}]}]}).encode()
        sig = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
        return client.post("/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig}).status_code
    assert push(secret=b"bad") == 403 and not sent
    assert push() == 200 and push() == 200 and push(phone_id="999", mid="m2") == 200
    assert len(sent) == 1 and sent[0][1]["to"] == "70000000000" and "Wok Point" in sent[0][1]["text"]["body"]


def test_meta_kazakh_number_is_retried_with_eight(client, monkeypatch):
    for k, v in {"META_TOKEN": "t", "META_PHONE_ID": "111", "META_APP_SECRET": "s", "META_VERIFY_TOKEN": "v"}.items():
        monkeypatch.setenv(k, v)
    tried = []

    class Fake:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, headers, json):
            tried.append(json["to"])
            ok = json["to"].startswith("78")
            return httpx.Response(200 if ok else 400, json={} if ok else {"error": {"code": 131030}})
    monkeypatch.setattr(main.httpx, "AsyncClient", Fake)
    asyncio.run(main.meta_handle({"from": "77000000000", "id": "kz1", "type": "text", "text": {"body": "привет"}}))
    assert tried == ["77000000000", "787000000000"]


def test_guest_can_delete_data(client):
    say = lambda t, s="guest-aaa": client.post("/api/chat", json={"session": s, "text": t}).json()["reply"]
    assert client.get("/privacy").status_code == 200
    say("пицца с ананасами")
    say("хочу устриц", "guest-bbb")
    assert "удалены" in say("Удали мои данные")
    left = {e["guest"] for e in main.store.events()}
    assert left == {main.guest_code("web:guest-bbb")}
    assert main.store.session(main.guest_code("web:guest-aaa"))[0] is None


def test_whatsapp_check_needs_password(client):
    assert client.get("/api/whatsapp/1").status_code == 401
    assert client.post("/api/whatsapp/1").status_code == 401


def test_d360_sandbox(client, monkeypatch):
    monkeypatch.setenv("D360_API_KEY", "k")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "bot.example.com")
    monkeypatch.delenv("PUBLIC_URL")
    sent = []

    class Fake:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, headers, json):
            assert headers == {"D360-API-KEY": "k"}
            sent.append((url, json))
            return httpx.Response(201)
    monkeypatch.setattr(main.httpx, "AsyncClient", Fake)
    asyncio.run(main.d360_register())
    path = "/d360/" + main.d360_secret()
    assert sent.pop() == (main.D360 + "/configs/webhook", {"url": "https://bot.example.com" + path})

    def push(msg, where=path):
        return client.post(where, json={"entry": [{"changes": [{"field": "messages", "value": {"messages": [msg]}}]}]}).status_code
    text = {"type": "text", "text": {"body": "Азиатское на двоих до 7000"}}
    assert push({"from": "70000000000", "id": "a", **text}, "/d360/wrong") == 403 and not sent
    assert push({"from": "70000000000", "id": "a", **text}) == push({"from": "70000000000", "id": "a", **text}) == 200
    assert len(sent) == 1 and sent[0][1]["to"] == "70000000000" and "Wok Point" in sent[0][1]["text"]["body"]
    push({"from_user_id": "KZ.1", "id": "b", **text})
    assert sent[1][1]["recipient"] == "KZ.1" and "to" not in sent[1][1]
    assert client.get("/api/d360").status_code == 401
