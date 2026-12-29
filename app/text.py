"""Нормализация текста: казахские буквы, русская раскладка, окончания."""
import re
from functools import lru_cache

# Гости часто пишут по-казахски русской раскладкой: «маган еки адамга».
# Приводим оба варианта к одному виду и дальше сравниваем только его.
_FOLD = str.maketrans("әғқңөұүіһё", "агкноууихе")
_ENDINGS = re.compile(
    r"(ами|ями|ого|его|ему|ому|ыми|ими|ой|ей|ую|юю|ая|яя|ое|ее|ые|ие|ый|ий|"
    r"ам|ям|ах|ях|ов|ев|ом|ем|а|я|ы|и|у|ю|о|е|ь)$")

_ALIASES = [
    (r"coca[\s-]*cola|кока[\s-]*кол\w*|\bкол[аыуе]\b|\bколой\b", "кола"),
    (r"бе[сш][бп]армак", "бешбармак"),
    (r"\bпалау\w*", "плов"),
    (r"картошк\w*\s+фри|картоф\w*\s+фри|\bфри\b", "фри"),
    (r"\bкымыз\b", "кумыс"),
    (r"фанчоз", "фунчоз"),
    (r"жаренн", "жарен"),
    (r"пепперони|пеперони", "пепперони"),
    (r"пиццет", "пицц"),
    (r"онегири", "онигири"),
    (r"\bсуши\b", "роллы"),
]


@lru_cache(20000)
def norm(s: str) -> str:
    s = (s or "").lower().translate(_FOLD)
    for pat, rep in _ALIASES:
        s = re.sub(pat, rep, s)
    return s


@lru_cache(20000)
def stem(tok: str) -> str:
    cut = _ENDINGS.sub("", tok)
    return cut if len(cut) >= 3 else tok


def tokens(s: str) -> list[str]:
    """Основы слов нормализованной строки."""
    return [stem(t) for t in re.findall(r"[a-zа-я0-9]+", norm(s))]


def same(a: str, b: str) -> bool:
    """Совпадают ли две основы (с запасом на казахские окончания)."""
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= 4 and long.startswith(short) and len(long) - len(short) <= 4


def money(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " ₸"
