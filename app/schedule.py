"""Часы работы, доставка и минимальные 60 минут на заказ."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .menu import DELIVERY, MIN_MINUTES, RESTAURANTS

TZ = ZoneInfo("Asia/Aqtobe")
_h = lambda s: int(s[:2]) * 60 + int(s[3:])
DELIVERY_OPEN, DELIVERY_CLOSE = _h(DELIVERY["opens"]), _h(DELIVERY["closes"])


def now_local() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def _inside(t: datetime, opens: int, closes: int) -> bool:
    """Время t внутри смены. Смена может закончиться после полуночи."""
    m = t.hour * 60 + t.minute
    return opens <= m <= closes or opens <= m + 1440 <= closes


def _shift_ok(t: datetime, opens: int, closes: int) -> bool:
    """Весь час приготовления и выдача попадают в одну смену."""
    day = t.replace(hour=0, minute=0)
    for start in (day, day - timedelta(days=1)):
        if start + timedelta(minutes=opens + MIN_MINUTES) <= t <= start + timedelta(minutes=closes):
            return True
    return False


def open_branches(restaurant: str, t: datetime) -> list[str]:
    """Адреса, где заказ будет готов к моменту t."""
    return [a for a, o, c in RESTAURANTS[restaurant].branches if _shift_ok(t, o, c)]


def is_open(restaurant: str, t: datetime) -> bool:
    return any(_inside(t, o, c) and not (t.hour * 60 + t.minute) in (c, c - 1440)
               for _, o, c in RESTAURANTS[restaurant].branches)


def feasible(restaurants, mode, t: datetime, now: datetime) -> bool:
    """Успеют ли все рестораны корзины к моменту t."""
    if t < now + timedelta(minutes=MIN_MINUTES):
        return False
    if mode == "delivery" and not _inside(t, DELIVERY_OPEN, DELIVERY_CLOSE):
        return False
    return all(open_branches(r, t) for r in restaurants)


def earliest(restaurants, mode, now: datetime, after: datetime | None = None) -> datetime:
    t = max(now + timedelta(minutes=MIN_MINUTES), after or now)
    if t.minute % 5:
        t += timedelta(minutes=5 - t.minute % 5)
    for _ in range(3 * 24 * 12):
        if feasible(restaurants, mode, t, now):
            return t
        t += timedelta(minutes=5)
    raise ValueError("нет подходящего времени")


def hours_text(restaurant: str) -> str:
    f = lambda m: "24:00" if m == 1440 else f"{m % 1440 // 60:02d}:{m % 60:02d}"
    br = RESTAURANTS[restaurant].branches
    if len(br) == 1:
        return f"{f(br[0][1])}–{f(br[0][2])}"
    return "; ".join(f"{a}: {f(o)}–{f(c)}" for a, o, c in br)


def when_text(t: datetime, now: datetime, lang="ru") -> str:
    hm = t.strftime("%H:%M")
    d = (t.date() - now.date()).days
    if d == 0:
        return f"сегодня в {hm}" if lang == "ru" else f"бүгін {hm}"
    if d == 1:
        return f"завтра в {hm}" if lang == "ru" else f"ертең {hm}"
    return t.strftime("%d.%m ") + hm
