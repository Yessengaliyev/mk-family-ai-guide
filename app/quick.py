"""Подсказки для веб-чата: кнопки быстрых ответов и корзина. На разговор не влияют, только читают его состояние.

Каждая кнопка отправляет обычную фразу, такую же, как если бы гость набрал её сам.
"""
from datetime import datetime, timedelta

from . import schedule
from .dialog import Bot
from .menu import FREE_FROM, ITEMS, RESTAURANTS
from .planner import CUISINE_KK, by_restaurant, total


def b(label: str, text: str | None = None, main=False) -> dict:
    return {"label": label, "text": text or label, "main": main}


def buttons(state: dict | None, last: str, now: datetime) -> list[dict]:
    if not state:
        return []
    bot = Bot(state, now)
    t, stage, low = bot.t, state["stage"], last.lower()
    yes = lambda ru, kk: b(t(ru, kk), t("да", "иә"), True)
    no = lambda ru, kk: b(t(ru, kk), t("нет", "жоқ"))
    if state.get("ask_allergy"):
        return [b(t("Орехи", "Жаңғақ")), b(t("Молочное", "Сүт өнімдері")), b(t("Яйца", "Жұмыртқа")), b(t("Рыба и морепродукты", "Балық, теңіз өнімдері")), b(t("Глютен", "Глютен"))]
    if stage == "choose":
        return [no("Ничего не подходит", "Ештеңе ұнамайды")]
    if stage == "proposed":
        return [yes("Да, оформляем", "Иә, рәсімдейміз"), b(t("Показать другое", "Басқасын көрсет"), t("другое", "басқасын көрсет")),
                b(t("Подешевле", "Арзанырақ")), b(t("Что попить?", "Сусын бар ма?"), t("напитки есть?", "сусын бар ма"))] + (
                    [] if bot.prefs.allergies else [b(t("Есть аллергия", "Аллергия бар"), t("у меня аллергия", "менде аллергия бар"))])
    if stage == "upsell":
        return [yes("Добавить", "Қосыңыз"), no("Не нужно", "Керек емес")]
    if stage == "confirm":
        return [yes("Да, всё верно", "Иә, бәрі дұрыс"), no("Изменить", "Өзгерту")]
    if stage == "done":
        return [b(t("Новый заказ", "Жаңа тапсырыс"), t("начать заново", "қайтадан бастайық"), True)]
    if stage == "details" and state["cart"]:
        return _details(bot, now)
    people = "на сколько человек" in low or "сколько вас" in low or "неше адам" in low
    spicy = "острое или" in low or "ащы ма" in low
    if people and spicy:
        return [b(t("Я один, неострое", "Бір адамға, ащы емес")), b(t("Нас двое, неострое", "Екі адамға, ащы емес")),
                b(t("Нас двое, острое", "Екі адамға, ащы")), b(t("Нас четверо, неострое", "Төрт адамға, ащы емес"))]
    if spicy:
        return [b(t("Неострое", "Ащы емес")), b(t("Острое", "Ащы"))]
    if stage == "clarify" and state["asked"] and people:
        return [b(t("Я один", "Бір адамға")), b(t("Нас двое", "Екі адамға")), b(t("Нас трое", "Үш адамға")), b(t("Нас пятеро", "Бес адамға"))]
    return [b(t("Плов на двоих", "Екі адамға палау")), b(t("Азиатское на двоих до 7 000 ₸", "Екі адамға азия тағамы, 7 000 ₸ дейін")),
            b(t("Что-нибудь сладкое", "Тәтті бірдеңе")), b(t("Выбери сам", "Өзің таңда"))]


def _details(bot: Bot, now: datetime) -> list[dict]:
    t, miss, o = bot.t, bot.missing(), bot.s["order"]
    if miss == "mode":
        return [b(t("Доставка", "Жеткізу керек")), b(t("Самовывоз", "Өзім алып кетемін"))]
    if miss == "zone":
        return [b(t("По городу", "Қала ішінде")), b(t("За город", "Қала сыртына"))]
    if miss == "address":
        return [b(t("Пример: ул. Тестовая 5", "Мысалы: Тестовая көшесі 5"), t("ул. Тестовая 5", "Тестовая көшесі 5"))]
    if miss == "time":
        rests, mode = bot.rests(), o["mode"] or "delivery"
        first = schedule.earliest(rests, mode, now)
        out = [b(t("Как можно скорее", "Тезірек"), t(f"к {first:%H:%M}", f"сағат {first:%H:%M}"), True)] if first.date() == now.date() else []
        hour = first.replace(minute=0) + timedelta(hours=1)
        while len(out) < 4 and hour.date() == now.date():
            if schedule.feasible(rests, mode, hour, now):
                out.append(b(t(f"К {hour:%H:%M}", f"Сағат {hour:%H:%M}")))
            hour += timedelta(hours=2 if len(out) > 1 else 1)
        return out
    if miss == "branch":
        r = next((r for r in bot.rests() if len(schedule.open_branches(r, bot.wanted_time())) > 1), None)
        return [b(a) for a in schedule.open_branches(r, bot.wanted_time())] if r else []
    return [b("Kaspi"), b(t("Карта", "Картамен"), t("картой", "картамен")), b(t("Наличные", "Қолма-қол"))]


def cart(state: dict | None) -> dict:
    """Заказ для боковой панели. Суммы те же, что в ответах бота: их считает planner."""
    if not state or not state["cart"]:
        return {"items": [], "total": 0, "free": None, "done": False}
    c, zone = state["cart"], state["order"]["zone"] or "city"
    sums, free = by_restaurant(c), None
    if len(sums) == 1 and state["order"]["mode"] != "pickup":
        free = {"from": FREE_FROM[zone], "left": max(0, FREE_FROM[zone] - total(c)), "zone": zone}
    return {"items": [{"title": ITEMS[k].title, "portion": ITEMS[k].portion, "role": ITEMS[k].role, "restaurant": ITEMS[k].restaurant,
                       "qty": q, "sum": ITEMS[k].price * q} for k, q in c.items()],
            "total": total(c), "free": free, "done": state["stage"] == "done"}


def restaurants(now: datetime) -> list[dict]:
    """Плитки на стартовом экране: что за кухня и открыто ли сейчас."""
    return [{"name": r.name, "ru": r.cuisine, "kk": CUISINE_KK.get(r.name, r.cuisine), "open": schedule.is_open(r.name, now)} for r in RESTAURANTS.values()]
