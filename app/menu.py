"""База меню: загрузка и улучшение тегов. Единственный источник блюд и цен."""
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .text import norm, tokens

DATA = Path(__file__).resolve().parent.parent / "data" / "MK_Family_menu_database.json"

# Роль позиции в заказе. Категории сайта слишком разные, сводим их к нескольким.
ROLE_BY_CATEGORY = {
    "main": ["Донер Кебаб", "Дурум", "Бургер", "Пицца/Пиде", "Воккер", "Кебабы", "Пицца", "Чикен",
             "Ролл/Бургер", "Роллы", "Боулы", "Пиццеты", "Паста и Азия", "Азия", "Бургеры и сэндвичи",
             "Основные блюда", "Горячие блюда", "Лагманы", "Мангал", "Пицца/бургеры", "Тесто",
             "Японская кухня", "Блюда из печи", "Блюда на мангале", "Турецкая кухня", "Паста"],
    "breakfast": ["Завтраки", "Сладкие завтраки", "Боул брекфест", "Круассан сэндвич"],
    "soup": ["Супы"],
    "salad": ["Салаты", "Салат"],
    "side": ["Гарнир", "Гарниры"],
    "bread": ["Выпечка и хлеб", "Хлеб", "Выпечка"],
    "snack": ["Закуски", "Холодные закуски", "Горячие закуски"],
    "sauce": ["Соусы"],
    "drink": ["Напитки", "Холодные напитки", "Кисломолочные напитки", "Лимонады",
              "Прохладительные напитки", "Горячие напитки", "Авторский чай"],
    "dessert": ["Десерты", "Пахлава", "Сладости к чаю", "Снеки"],
    "kids": ["Детское меню"],
    "combo": ["Комбо"],
    "platter": ["Блюда на компанию"],
}
_CAT = {c: role for role, cats in ROLE_BY_CATEGORY.items() for c in cats}

# Ручные исправления после проверки базы: id -> роль.
ROLE_FIX = {
    "MK083": "snack", "MK084": "snack", "MK088": "snack",  # онигири 107-130 г, это не обед
    "MK085": "snack",                                       # «Вулкан» 170 г
    "MK099": "bread", "MK100": "side", "MK040": "snack",
    "MK015": "platter", "MK484": "platter", "MK457": "platter", "MK572": "platter", "MK588": "platter",
    "MK295": "snack", "MK303": "snack",
    "MK463": "snack", "MK464": "snack", "MK465": "snack", "MK469": "snack", "MK470": "snack",
    "MK335": "bread", "MK341": "main", "MK487": "main", "MK488": "main",
    "MK421": "main", "MK423": "main", "MK424": "main", "MK425": "main", "MK426": "main",
    "MK671": "main", "MK672": "main", "MK674": "main", "MK159": "main", "MK160": "main",
    "MK238": "dessert", "MK239": "dessert",
}
# «Спешл меню» Traveler's Coffee: в одной категории и кофе, и паста.
for _i in range(627, 636):
    ROLE_FIX[f"MK{_i}"] = "drink"
ROLE_FIX.update({"MK636": "salad", "MK657": "salad", "MK640": "snack", "MK641": "snack", "MK642": "snack",
                 "MK638": "breakfast", "MK639": "breakfast", "MK644": "breakfast", "MK648": "breakfast",
                 "MK649": "breakfast", "MK650": "breakfast", "MK652": "breakfast", "MK653": "breakfast"})
for _i in (637, 643, 645, 646, 647, 651, 654, 655, 656):
    ROLE_FIX[f"MK{_i}"] = "main"

# На сколько человек блюдо. (число, точно ли это сказано в базе)
SERVES_FIX = {
    "MK005": (2, True), "MK054": (2, True), "MK055": (2, True), "MK056": (2, False),
    "MK003": (2, False), "MK004": (2, False),
    "MK260": (4, False), "MK326": (6, True), "MK327": (4, True), "MK328": (5, True),
    "MK325": (4, False), "MK329": (7, False), "MK330": (4, False), "MK331": (2, False),
    "MK404": (2, True), "MK405": (4, True), "MK457": (2, True), "MK484": (2, False),
    "MK514": (2, True), "MK515": (2, True), "MK516": (2, True), "MK517": (3, True),
    "MK572": (4, False), "MK588": (2, True), "MK015": (3, False),
    "MK761": (2, True), "MK762": (2, True), "MK763": (2, True),
}

MEAT = {
    "курица": r"кури|курин|куроч|цыпл|чикен|chicken|товук|тавук|крылыш|стрипс|наггетс|шницел|якитори|цезарь",
    "говядина": r"говя|телят|бефстр|биф|beef|ростбиф|мраморн|cheeseburger|чизбургер|гамбургер|бургер|болоньез",
    "баранина": r"баран|ягн|корейк|курдю|куйрык",
    "конина": r"конин|казы|жая|жал\b|карта\b|шужык|бешбармак",
    "мясо": r"мяс|фарш|котлет|колбас|суджук|пепперони|ветчин|бекон|салями|кефте|кофте|кебаб|шашлык|люля|донер|дурум|"
            r"куырдак|каурма|кабырга|кабург|печен|субпродукт|рубец|карын|\bет\b|етпен|митбол|пельмен|чучвар|"
            r"манты|тушпара|сорпа|шурпа|шорпа|бульон|долма|самса с мяс|ассорти «дастур|сосиск|карбонара|язык|"
            r"плов|нарын|лагман|гуляш|адана|искандер|рулет из|кеспе|рамен|мастава|мошава|угра",
}
FISH = r"рыб|лосос|семг|сазан|осетр|судак|форел|тунец|тунц|балык|кревет|кальмар|краб|мидии|морепрод|икр|угр[яе]|" \
       r"филадельф|норвежск|уха\b|анчоус|том.?ям|креветк|каспий|атырау"
INGREDIENTS = {
    "молочное": r"сыр|молок|молоч|сливк|сливоч|йогурт|сметан|пармезан|моцарелл|страчател|фета|брынз|творо|кефир|"
                r"айран|латте|капучино|раф\b|милкшейк|крем|чизкейк|чиз|cheese|масл[ао] слив|сгущ|курт|каймак|"
                r"кумыс|шубат|мороженое|маскарпоне|рикотт|бешамель|пломбир|морожен|гауда|чеддер|пюре|иримшик|"
                r"альфредо|карбонара|цезар|филадельф|коже|шоколад|панкейк|блин|вафл|круассан|пахлав|торт|пирожн",
    "орехи": r"орех|фисташ|миндал|арахис|фундук|кешью|пекан|грецк|пралине|нутелл|дубайск|пахлав|марципан|"
             r"макарун|гранол|жент|кунжут",
    "глютен": r"тест|хлеб|булоч|лапш|паст|лаваш|лепеш|пицц|круассан|бургер|панир|мук|багет|тост|гренк|пшен|булгур|"
              r"самс|манты|лагман|дурум|вафл|панкейк|блин|торт|пахлав|сухар|нан\b|симит|рамен|удон|пиде|баурсак|"
              r"соев|цезар|темпур|бешбармак|кеспе|чебурек|ролл|донер|сэндвич",
    "яйца": r"яйц|яич|омлет|майонез|глазунь|скрэмбл|пашот|цезар|панкейк|блин|вафл|торт|пирожн|сырник|чизкейк|менемен|"
            r"шакшук|карбонара",
    "рыба и морепродукты": FISH,
    "соя": r"соев|соя|тофу|терияк|удон|вок|рамен",
    "лук": r"лук\b|лука\b|луком|луков|лучок|шалот",
    "чеснок": r"чесно|гарлик",
    "грибы": r"гриб|шампиньон|вешенк|трюфел",
    "помидоры": r"помидор|томат|черри|кетчуп|маргарит",
    "кинза": r"кинз|зелень|зелен",
    "свинина": r"свин",
    "курица": MEAT["курица"],
    "говядина": MEAT["говядина"],
    "баранина": MEAT["баранина"],
    "конина": MEAT["конина"],
}
# Название и описание на сайте расходятся: об этом бот предупреждает.
MISMATCH = {"MK009", "MK113", "MK194"}


@lru_cache(None)
def _meat(text: str) -> frozenset:
    return frozenset(k for k, p in MEAT.items() if re.search(p, text))


@dataclass(frozen=True)
class Item:
    id: str
    restaurant: str
    category: str
    name: str
    price: int
    portion: str
    grams: int
    role: str
    serves: int
    serves_exact: bool
    spicy: bool
    spicy_note: str
    description: str
    text: str            # всё, что известно о блюде, в нормализованном виде
    toks: tuple          # основы слов названия
    known: bool          # есть ли описание или состав

    @property
    def meat(self) -> frozenset:
        return _meat(self.text)

    @property
    def vegetarian(self) -> bool:
        return self.known and self.role != "combo" and not self.meat and not re.search(FISH, self.text)

    def contains(self, what: str) -> bool:
        pat = INGREDIENTS.get(what)
        if pat:
            return bool(re.search(pat, self.text))
        return any(t in self.text for t in tokens(what) if len(t) >= 3)

    @property
    def title(self) -> str:
        n = self.name
        return n.capitalize() if n.isupper() else n


@dataclass(frozen=True)
class Restaurant:
    name: str
    cuisine: str
    branches: tuple      # (адрес, открытие в минутах, закрытие в минутах)


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _load():
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    rests = {}
    for r in raw["restaurants"]:
        br = []
        for b in r["branches"]:
            o, c = _minutes(b["opens"]), _minutes(b["closes"])
            br.append((b["address"], o, c if c > o else c + 1440))  # «02:00» уже следующий день
        rests[r["name"]] = Restaurant(r["name"], r["cuisine"], tuple(br))
    items = {}
    for m in raw["menu"]:
        text = norm(" ".join([m["name"], m["description"], m["composition"], m["main_protein_auto"]]))
        serves, exact = SERVES_FIX.get(m["id"], (1, False))
        items[m["id"]] = Item(
            id=m["id"], restaurant=m["restaurant"], category=m["category"], name=m["name"],
            price=m["price_kzt"], portion=m["portion"], grams=m["weight_g"] or 0,
            role=ROLE_FIX.get(m["id"], _CAT.get(m["category"], "main")), serves=serves, serves_exact=exact,
            spicy=m["spiciness"] == "острое", spicy_note=m["spiciness_note"],
            description=m["composition"] or m["description"], text=text,
            toks=tuple(tokens(m["name"])), known=bool(m["description"] or m["composition"]))
    return raw["delivery"], rests, items


DELIVERY, RESTAURANTS, ITEMS = _load()
COURIER_FROM = DELIVERY["courier_from_kzt"]
FREE_FROM = {"city": DELIVERY["free_from_city_kzt"], "suburb": DELIVERY["free_from_suburb_kzt"]}
MIN_MINUTES = DELIVERY["min_minutes"]


def of(restaurant: str) -> list[Item]:
    return [i for i in ITEMS.values() if i.restaurant == restaurant]
