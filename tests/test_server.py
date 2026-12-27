import base64
import hashlib
import hmac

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
                 dishes=[], mode="none", zone="none", address="", payment="none", in_minutes=0, clock="")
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
