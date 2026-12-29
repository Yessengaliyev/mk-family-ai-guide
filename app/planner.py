"""Подбор ресторана и набора блюд. Все суммы считает этот код, а не языковая модель."""
import re
from collections import OrderedDict
from dataclasses import dataclass, field

from .menu import COURIER_FROM, FISH, ITEMS, MISMATCH, RESTAURANTS, Item, of
from .text import norm, same, stem, tokens

_NOISE = set(tokens("хочу хотим можно мне нам нас есть еще пожалуйста порция порции дайте для или без который какой нибудь что керек маган бар"))

# Какие рестораны подходят под кухню, по порядку. Второй элемент: слова, по которым
# внутри ресторана выбираются характерные блюда.
CUISINE_MAP = {
    "asian": (["Wok Point", "Afsona Family", "Friday"], "вок|рис|рамен|лапш|ролл|сомян|фунчоз|удон|том|тибян|америка|филадел"),
    "korean": (["Wok Point"], "кимчи|рамен|токпокк|чикен|яннем|хани"),
    "japanese": (["Wok Point", "Friday", "Afsona Family"], "ролл|рамен|филадел|онигири|гейш|вулкан|америка|темпур|аляск|канад|голливуд"),
    "kazakh": (["Sarqyt", "AFSONA", "Afsona Family"], "бешбармак|куырдак|манты|кабырга|казы|конин"),
    "uzbek": (["AFSONA", "Afsona Family"], "плов|лагман|манты|казан|шашлык|нарын|долма"),
    "turkish": (["Taksim Fast Food", "Sarqyt", "NAN Cakes&Bakes"], "донер|дурум|кебаб|пиде|кофте|кефте|шашлык|адана|гювеч"),
    "european": (["NAN Cakes&Bakes", "Traveler's Coffee"], "паст|пицц|лазань|фетучини|стейк|шницел|равиол|фрикасе"),
    "georgian": (["Afsona Family", "AFSONA"], "хачапури|оджахури"),
    "fastfood": (["Taksim Fast Food", "Friday"], "бургер|донер|дурум|шницел|фри"),
    "coffee": (["Traveler's Coffee", "NAN Cakes&Bakes"], ""),
    "breakfast": (["Traveler's Coffee", "NAN Cakes&Bakes", "Afsona Family"], ""),
    "dessert": (["NAN Cakes&Bakes", "Traveler's Coffee", "AFSONA"], ""),
    "light": (["NAN Cakes&Bakes", "AFSONA", "Traveler's Coffee", "Wok Point", "Sarqyt"], "салат|суп|боул"),
    "hot": (["AFSONA", "Wok Point", "Afsona Family", "Sarqyt"], "плов|лагман|казан|рамен|кеспе|бешбармак|куырдак"),
}
CUISINE_NAME = {
    "asian": ("азиатские блюда", "азия тағамдары"), "korean": ("корейские блюда", "корей тағамдары"),
    "japanese": ("роллы и рамен", "роллдар мен рамен"), "kazakh": ("казахские блюда", "қазақ тағамдары"),
    "uzbek": ("узбекские блюда", "өзбек тағамдары"), "turkish": ("турецкие блюда", "түрік тағамдары"),
    "european": ("европейские блюда", "еуропа тағамдары"), "georgian": ("грузинские блюда", "грузин тағамдары"),
    "fastfood": ("сытный фастфуд", "тойымды фастфуд"), "coffee": ("кофейня", "кофехана"),
    "breakfast": ("завтраки", "таңғы ас"), "dessert": ("десерты", "десерттер"),
    "light": ("салаты и супы", "салаттар мен көжелер"), "hot": ("горячие сытные блюда", "ыстық тойымды тағамдар"),
}
SIGNATURE = {
    "Taksim Fast Food": "донер|дурум|кебаб|пиде", "Wok Point": "вок|рис|рамен|сомян|фунчоз", "Friday": "шницел|кебаб|ролл",
    "NAN Cakes&Bakes": "паст|пицц|бургер|удон|шашлыч", "AFSONA": "плов|лагман|манты|казан", "Afsona Family": "плов|лагман|манты|чикен",
    "Sarqyt": "бешбармак|куырдак|манты", "Traveler's Coffee": "паст|лапша|шницел|бифштекс|бургер",
}
DEFAULT_ORDER = ["AFSONA", "Taksim Fast Food", "Wok Point", "NAN Cakes&Bakes", "Afsona Family", "Friday", "Traveler's Coffee", "Sarqyt"]
FAMILIES = ["бешбармак", "плов", "лагман", "манты", "донер", "дурум", "пицц", "пиде", "бургер", "ролл", "рамен", "рис", "куырдак",
            "шашлык", "люля", "кебаб", "паст", "фетучини", "лапша", "казан", "шницел", "удон", "суп", "омлет", "сырник", "чизкейк", "торт"]


@dataclass
class Prefs:
    cuisine: str | None = None
    restaurant: str | None = None
    people: int | None = None
    budget: int | None = None
    spicy: bool | None = None
    exclude: list = field(default_factory=list)
    allergies: list = field(default_factory=list)
    avoid: list = field(default_factory=list)           # блюда, от которых гость отказался
    avoid_restaurants: list = field(default_factory=list)
    vegetarian: bool = False
    kids: bool = False

    @property
    def restricted(self) -> bool:
        return bool(self.exclude or self.allergies or self.vegetarian)


# «Не хочу азиатское»: какие рестораны тогда не предлагать.
CUISINE_HOME = {"asian": ["Wok Point"], "korean": ["Wok Point"], "japanese": ["Wok Point"], "kazakh": ["Sarqyt"],
                "uzbek": ["AFSONA", "Afsona Family"], "turkish": ["Taksim Fast Food"], "fastfood": ["Taksim Fast Food", "Friday"],
                "european": ["NAN Cakes&Bakes", "Traveler's Coffee"]}


def refused(i: Item, avoid: list) -> bool:
    return any(q and all(_hit(t, i) for t in q) for q in ([t for t in tokens(a) if len(t) >= 3] for a in avoid))


def allowed(i: Item, p: Prefs) -> bool:
    if i.restaurant in p.avoid_restaurants or p.avoid and refused(i, p.avoid):
        return False
    if p.spicy is False and i.spicy:
        return False
    if p.vegetarian and not i.vegetarian:
        return False
    bans = p.exclude + p.allergies
    if bans:
        # состав неизвестен или это набор из нескольких блюд: не рискуем
        if not i.known or i.role in ("combo",):
            return False
        if any(i.contains(b) for b in bans):
            return False
    return True


def why_not(i: Item, p: Prefs) -> list[str]:
    """Чем блюдо не подходит под ограничения гостя."""
    r = []
    if i.restaurant in p.avoid_restaurants or refused(i, p.avoid):
        r.append("вы просили не предлагать")
    if p.spicy is False and i.spicy:
        r.append("острое")
    if p.vegetarian and not i.vegetarian:
        r.append("с мясом или рыбой" if i.meat else "состав не подтверждён")
    for b in dict.fromkeys(p.exclude + p.allergies):
        if i.contains(b):
            r.append(b)
        elif not i.known or i.role == "combo":
            r.append(f"{b}: состав неизвестен")
    return r


def family(i: Item) -> str:
    n = norm(i.name)
    return next((f for f in FAMILIES if f in n), i.id)


def total(cart: dict) -> int:
    return sum(ITEMS[k].price * q for k, q in cart.items())


def by_restaurant(cart: dict) -> "OrderedDict[str, int]":
    out = OrderedDict()
    for k, q in cart.items():
        r = ITEMS[k].restaurant
        out[r] = out.get(r, 0) + ITEMS[k].price * q
    return out


# ------------------------------------------------------------------ набор под бюджет
def main_roles(p: Prefs):
    if p.cuisine == "breakfast":
        return ("breakfast",)
    if p.cuisine == "dessert":
        return ("dessert",)
    if p.cuisine == "coffee":
        return ("drink",)
    if p.cuisine == "light":
        return ("salad", "soup")
    if p.vegetarian or p.exclude or p.allergies:
        return ("main", "breakfast", "soup")
    return ("main",)


def compose(restaurant: str, p: Prefs, avoid=()) -> dict | None:
    """Собирает набор на всех гостей. None, если в бюджет не уложиться."""
    n, budget = p.people or 1, p.budget
    roles = main_roles(p)
    words = CUISINE_MAP[p.cuisine][1] if p.cuisine else ""
    words = words or SIGNATURE[restaurant]
    pool = [i for i in of(restaurant) if i.role in roles and allowed(i, p) and i.id not in avoid and i.id not in MISMATCH]
    if p.cuisine == "coffee":
        pool = [i for i in pool if i.category in ("Горячие напитки", "Спешл меню") and "чай" not in norm(i.name)]
    if p.kids and n == 1:
        kids = [i for i in of(restaurant) if i.role == "kids" and allowed(i, p) and i.id not in avoid]
        pool = kids or pool
    if p.spicy is True:
        pool = [i for i in pool if i.spicy] or pool
    share = budget / n if budget else None
    if share:
        pool = [i for i in pool if i.price <= share]
    if not pool:
        return None
    prices = sorted(i.price for i in pool)
    median = prices[len(prices) // 2]
    # На большую компанию оставляем часть бюджета на салаты, хлеб и напитки
    target = min(share * (0.82 if n >= 4 else 0.92), median * 1.35) if share else median

    def score(i: Item) -> float:
        s = -abs(i.price - target) / target
        s += 0.7 if any(w in norm(i.name) for w in words.split("|") if w) else 0
        s += 0.25 if i.grams >= 350 else (-0.6 if 0 < i.grams < 230 and "main" in roles and i.role == "main" else 0)
        s -= 0.25 if "острым перцем" in i.spicy_note or "пикантн" in i.spicy_note else 0
        s -= 0.8 if i.role == "soup" and p.cuisine != "light" else 0
        s -= 1.5 if not i.known else 0
        return s

    ranked = sorted(pool, key=lambda i: (-score(i), i.id))
    kinds = 1 if n == 1 else 2 if n <= 3 else 3 if n <= 6 else 4 if n <= 10 else 5
    chosen, seen = [], set()
    for i in ranked:
        if family(i) not in seen:
            chosen.append(i)
            seen.add(family(i))
        if len(chosen) == kinds:
            break
    for i in ranked:
        if len(chosen) >= min(kinds, len(ranked)):
            break
        if i not in chosen:
            chosen.append(i)
    cart = {}
    for k in range(n):
        i = chosen[k % len(chosen)]
        cart[i.id] = cart.get(i.id, 0) + 1
    if p.kids and n > 1:   # одно взрослое блюдо меняем на детское
        kid = min((i for i in of(restaurant) if i.role == "kids" and allowed(i, p)), key=lambda i: i.price, default=None)
        last = chosen[(n - 1) % len(chosen)]
        if kid and (not budget or total(cart) - last.price + kid.price <= budget):
            cart[last.id] -= 1
            if not cart[last.id]:
                del cart[last.id]
            cart[kid.id] = cart.get(kid.id, 0) + 1
    if n >= 4 and "main" in roles:
        extras = [("salad", -(-n // 4)), ("bread", -(-n // 3)), ("drink", -(-n // 4))]
        for role, qty in extras:
            opts = [i for i in of(restaurant) if i.role == role and allowed(i, p) and i.id not in cart]
            if role == "drink":
                opts = [i for i in opts if "1" in i.portion and "лит" in i.portion and "айран" not in norm(i.name)
                        and i.price < 3000] or [i for i in opts if "500" in i.portion]
                qty = qty if opts and "лит" in opts[0].portion else n
            if role == "bread":
                opts = [i for i in opts if i.price <= 1100]
            opts.sort(key=lambda i: i.price)
            for i in opts:
                k = qty
                while k and budget and total(cart) + i.price * k > budget:
                    k -= 1
                if k and (k >= qty / 2):
                    cart[i.id] = k
                    break
    if budget and total(cart) > budget:
        return None
    return cart


def candidates(p: Prefs) -> list[str]:
    return [r for r in _candidates(p) if r not in p.avoid_restaurants]


def _candidates(p: Prefs) -> list[str]:
    if p.restaurant:
        return [p.restaurant]
    if p.cuisine:
        return CUISINE_MAP[p.cuisine][0]
    if p.kids:
        return ["Afsona Family", "NAN Cakes&Bakes", "AFSONA"]
    if p.vegetarian:
        return ["NAN Cakes&Bakes", "Traveler's Coffee", "AFSONA", "Afsona Family", "Taksim Fast Food", "Wok Point", "Sarqyt"]
    if p.budget and p.people and p.budget / p.people < 3400:
        return ["Taksim Fast Food", "Wok Point", "AFSONA", "Traveler's Coffee", "Friday", "Afsona Family", "NAN Cakes&Bakes", "Sarqyt"]
    return DEFAULT_ORDER


def cheapest(p: Prefs, restaurants=None) -> dict | None:
    """Самый дешёвый сытный вариант на всех: для честного ответа на нереальный бюджет."""
    n = p.people or 1
    q = Prefs(cuisine=None, spicy=p.spicy, exclude=p.exclude, allergies=p.allergies, vegetarian=p.vegetarian)
    roles = main_roles(p if p.cuisine else q)
    pool = [i for r in (restaurants or RESTAURANTS) for i in of(r)
            if i.role in roles and allowed(i, p) and i.id not in MISMATCH and i.known
            and (i.grams >= 300 or i.role != "main")]
    if not pool:
        return None
    best = min(pool, key=lambda i: (i.price, -i.grams))
    return {best.id: n}


# ------------------------------------------------------------------ поиск блюда
@dataclass
class Found:
    exact: list          # подходит всё, что назвал гость
    partial: list        # совпало только основное слово
    elsewhere: list      # точное совпадение, но в другом ресторане
    head: str            # основное слово запроса
    filtered: list       # нашлось, но не прошло по ограничениям


# Слова, которые означают целую группу позиций, а не название.
GROUPS = {
    "суп": lambda i: i.role == "soup", "салат": lambda i: i.role == "salad", "десерт": lambda i: i.role == "dessert",
    "напиток": lambda i: i.role == "drink",
    "коф": lambda i: i.role == "drink" and any(w in i.toks for w in tokens("капучино латте американо раф эспрессо")),
    "ча": lambda i: i.role == "drink" and "чай" in norm(i.name),
    "чай": lambda i: i.role == "drink" and "чай" in norm(i.name),
    "вод": lambda i: any(w in norm(i.name) for w in ("вода", "бонаква", "боржоми")),
    "рыб": lambda i: i.role in ("main", "soup", "salad", "snack") and bool(re.search(FISH, i.text.replace("том-ям", ""))),
    "хлеб": lambda i: i.role == "bread",
    "торт": lambda i: "торт" in norm(i.name),
    "шаурм": lambda i: any(w in norm(i.name) for w in ("донер", "дурум")),
    "шаверм": lambda i: any(w in norm(i.name) for w in ("донер", "дурум")),
    "ролл": lambda i: i.category in ("Роллы", "Японская кухня"),
    "мяс": lambda i: i.role == "main" and bool(i.meat),
}
GROUPS.update({stem(k): v for k, v in list(GROUPS.items())})
CUISINE_KK = {"Taksim Fast Food": "түрік фастфуды", "Wok Point": "паназиялық асхана", "Friday": "халал фастфуд",
              "NAN Cakes&Bakes": "кафе-наубайхана, түрік және еуропа асханасы", "AFSONA": "шығыс асханасы",
              "Afsona Family": "отбасылық мейрамхана, шығыс және азия асханасы", "Sarqyt": "қазақтың ұлттық асханасы",
              "Traveler's Coffee": "еуропа асханасы бар кофехана"}
NOT_LITERAL = {"шаурм", "шаверм"}      # такой позиции нет, показываем похожее и говорим об этом


def _hit(tok: str, i: Item) -> bool:
    if tok in GROUPS:
        return GROUPS[tok](i)
    return any(same(tok, t) for t in i.toks)


def search(text: str, restaurant: str | None, p: Prefs) -> Found:
    q = list(dict.fromkeys(t for t in tokens(text) if (len(t) >= 3 or t in ("s", "l")) and t not in _NOISE))
    if not q:
        return Found([], [], [], "", [])
    scope = list(ITEMS.values())
    if re.search(r"\bамерикано\b", norm(text)):      # кофе, а не «Американ боул» и «Тост американский»
        scope = [i for i in scope if i.role == "drink"]
    head = q[0]
    # «фисташковая пахлава», «куриный суп»: основным считаем слово-блюдо
    for t in q:
        if any(same(t, stem(f)) for f in FAMILIES) or t in GROUPS:
            head = t
            break
    heads = [i for i in scope if _hit(head, i)]
    rest = [t for t in q if t != head]
    # уточнение ищем и в описании: «пицца с грибами»
    in_name = [i for i in heads if all(_hit(t, i) for t in rest)]
    exact = in_name or [i for i in heads if rest and all(_hit(t, i) or t in i.text for t in rest)]
    if not heads and rest:
        heads = [i for i in scope if any(_hit(t, i) for t in rest)]
    if head in NOT_LITERAL:
        exact, heads = [], heads

    def key(i: Item):
        extra = sum(1 for t in i.toks if not any(same(t, x) for x in q))
        return (i.role in ("combo",), i.role == "kids" and not p.kids, extra, i.price)

    def dedupe(xs):
        out, seen = [], set()
        for i in sorted(xs, key=key):
            k = (i.restaurant, norm(i.name), i.price)
            if k not in seen:
                seen.add(k)
                out.append(i)
        return out

    exact, heads = dedupe(exact), dedupe(heads)
    if head == "рыб":       # сначала настоящие рыбные блюда, потом роллы и салаты
        exact.sort(key=lambda i: (i.role != "main" or i.category in ("Роллы", "Японская кухня"), not re.search(r"рыб|лосос|семг|сазан|осетр|судак|форел", norm(i.name))))
    here = [i for i in exact if not restaurant or i.restaurant == restaurant]
    elsewhere = [i for i in exact if restaurant and i.restaurant != restaurant]
    partial = [i for i in heads if i not in exact]
    if restaurant:
        partial.sort(key=lambda i: i.restaurant != restaurant)
    filtered = [i for i in here if not allowed(i, p)]
    return Found([i for i in here if allowed(i, p)], [i for i in partial if allowed(i, p)],
                 [i for i in elsewhere if allowed(i, p)], head, filtered)


def cover(items: list, n: int) -> dict:
    """Дешевле всего накормить n человек этими блюдами с учётом больших порций.

    При почти равной цене выигрывает вариант, где еды больше.
    """
    best = {0: (0.0, {})}
    for k in range(1, n + 1):
        for i in items:
            prev = best[max(0, k - i.serves)]
            cost = prev[0] + i.price - 0.5 * min(i.grams, 700 * i.serves)
            if k not in best or cost < best[k][0]:
                c = dict(prev[1])
                c[i.id] = c.get(i.id, 0) + 1
                best[k] = (cost, c)
    return best[n][1]


def cheaper(cart: dict, p: Prefs, can_serve) -> dict | None:
    """Набор на тех же гостей заметно дешевле текущего."""
    now, n = total(cart), p.people or 1
    if len(cart) == 1:      # просили конкретное блюдо: ищем такое же, но дешевле
        cur = ITEMS[next(iter(cart))]
        if family(cur) != cur.id:
            same_kind = [i for i in ITEMS.values() if family(i) == family(cur) and i.role == cur.role and i.price < cur.price
                         and i.serves >= cur.serves and allowed(i, p) and i.id not in MISMATCH and can_serve(i.restaurant)]
            if same_kind:
                return {min(same_kind, key=lambda i: i.price).id: cart[cur.id]}
    for part in (0.9, 0.8, 0.65, 0.5):
        q = Prefs(**{**p.__dict__, "budget": int(now * part), "people": n})
        for r in candidates(q):
            if can_serve(r) and (c := compose(r, q)):
                return c
    low = cheapest(p, [r for r in RESTAURANTS if can_serve(r)])
    return low if low and total(low) < now else None


# ------------------------------------------------------------------ допродажа
PAIRS = [
    ("плов|лагман|манты|бешбармак|куырдак|шашлык|самса|казан|нарын|кеспе|сорпа|люля",
     ["чай", "компот", "айран", "морс", "айс-ти"]),
    ("донер|дурум|пиде|кебаб|чопшиш|кофте|адана", ["айран", "кола", "морс", "компот"]),
    ("пицц|бургер|шницел|наггетс|фри|сэндвич|ролл с", ["кола", "фьюз", "лимонад", "сок"]),
    ("вок|рис|рамен|том|лапш|сомян|фунчоз|удон|ролл|онигири|филадел", ["фьюз", "сок", "кола", "айс-ти", "лимонад"]),
    ("капуч|латте|американо|раф", ["чизкейк", "торт", "круассан"]),
    ("завтрак|омлет|сырник|блин|вафл|каша|круассан|менемен|чизкейк|торт|пахлав", ["капучино", "американо", "чай", "сок"]),
]


def upsell(cart: dict, p: Prefs, need: int = 0) -> Item | None:
    """Одна подходящая позиция из того же ресторана. need: сколько не хватает до бесплатной доставки."""
    rest = max(by_restaurant(cart).items(), key=lambda x: x[1])[0]
    inside = [ITEMS[k] for k in cart if ITEMS[k].restaurant == rest]
    roles = {i.role for i in inside}
    names = norm(" ".join(i.name for i in inside))
    has_drink = "drink" in roles or any(i.role == "combo" for i in inside)
    left = p.budget - total(cart) if p.budget else None
    pool = [i for i in of(rest) if allowed(i, p) and i.id not in cart and not (i.spicy and p.spicy is not True)]
    big = (p.people or 1) >= 3
    order = []
    if not has_drink or names and all(i.role == "drink" for i in inside):
        wants = next((w for pat, w in PAIRS if any(x in names for x in pat.split("|"))), ["чай", "компот", "кола", "сок", "айран"])
        for w in wants:
            opts = [i for i in pool if i.role in ("drink", "dessert", "breakfast") and w in norm(i.name)]
            opts.sort(key=lambda i: (("лит" in i.portion) != big, i.price))
            order += opts
        order += sorted((i for i in pool if i.role == "drink"), key=lambda i: i.price)
    for role in ("dessert", "salad", "side", "snack"):
        if role not in roles:
            order += sorted((i for i in pool if i.role == role and i.price <= 3500), key=lambda i: (0 < i.grams < 90, i.price))
    order += sorted((i for i in pool if i.role == "main"), key=lambda i: i.price)[:1] if not order else []
    fits = [i for i in order if left is None or i.price <= left]
    if need:
        closing = [i for i in fits if need <= i.price <= need + 1500]
        if not closing:
            # чуть выше бюджета, но выгоднее платного курьера; бот прямо скажет о превышении
            wide = order + [i for i in pool if i.role == "side"]
            closing = sorted((i for i in wide if need <= i.price and i.price - (left or 0) <= COURIER_FROM), key=lambda i: i.price)
        if closing:
            return closing[0]
    return (fits or sorted(order[:6], key=lambda i: i.price) or [None])[0]
