"""Веб-чат: кнопки, корзина и картинки."""
import random
import re
from datetime import datetime
from pathlib import Path

import pytest

from app import quick
from app.dialog import Bot, new_state
from app.menu import ITEMS, RESTAURANTS

STATIC = Path(__file__).resolve().parent.parent / "static"
LOST = ("Не совсем понял", "Толық түсінбедім", "Не разобрал", "дегенді түсінбедім", "в меню наших ресторанов я не нашёл", "мәзірінен таппадым", "Не понял, какой", "түсінбедім. \n")


def say(state, text, now):
    return Bot(state, now).handle(text)


@pytest.mark.parametrize("lang", ["ru", "kk"])
@pytest.mark.parametrize("hour", [3, 11, 14, 22])
def test_every_button_is_understood(lang, hour):
    """Случайно нажимаем кнопки: бот понимает каждую и доводит заказ до конца."""
    rnd, now, stages = random.Random(hour), datetime(2026, 12, 29, hour, 7), set()
    for k in range(60):
        s = new_state()
        s["lang"], s["seed"] = lang, k
        last = say(s, "привет" if lang == "ru" else "сәлем", now)
        for _ in range(25):
            opts = [x["text"] for x in quick.buttons(s, last, now)]
            if s["stage"] == "choose":
                opts += [str(n) for n in range(1, len(s["options"]) + 1)] * 2
            assert opts, (s["stage"], last)
            text = rnd.choice(opts)
            stage, last = s["stage"], say(s, text, now)
            stages.add(s["stage"])
            assert not any(x in last for x in LOST), (stage, text, last)
            assert s["lang"] == lang, (text, last)
            c = quick.cart(s)
            assert c["total"] == sum(i["sum"] for i in c["items"])
            if s["stage"] == "done":
                break
    assert {"proposed", "upsell", "details", "confirm", "done"} <= stages


def test_start_screen(client=None):
    names = set(re.findall(r"['\"]([^'\"]+(?:'s Coffee)?)['\"]:'[0-9a-f-]+'", (STATIC / "chat.html").read_text().split("const ART=")[1].split("};")[0]))
    assert names == set(RESTAURANTS) == {r["name"] for r in quick.restaurants(datetime(2026, 12, 29, 14))}
    for ask in ("Хочу поесть в {}", "{} мейрамханасынан тамақ керек"):
        for r in RESTAURANTS:
            s, now = new_state(), datetime(2026, 12, 29, 14)
            a = say(s, ask.format(r), now)
            assert s["prefs"].get("restaurant") == r and not any(x in a for x in LOST), (r, a)


def test_all_pictures_exist():
    text = "".join((STATIC / f).read_text() for f in ("chat.html", "panel.html", "assets/food.js"))
    codes = set(re.findall(r"'([0-9a-f]{4,5}(?:-fe0f)?)'", text)) | set(re.findall(r"food/([0-9a-f-]+)\.webp", text))
    assert len(codes) > 30
    assert not [c for c in codes if not (STATIC / "assets/food" / f"{c}.webp").exists()]


def test_free_delivery_bar():
    s = new_state()
    k = next(i.id for i in ITEMS.values() if i.price < 7000)
    s["cart"] = {k: 1}
    assert quick.cart(s)["free"]["left"] == 7000 - ITEMS[k].price
    s["order"]["mode"] = "pickup"
    assert quick.cart(s)["free"] is None
