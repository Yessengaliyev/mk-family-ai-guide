"""Разбор сообщения гостя в параметры по правилам.

Работает без интернета и ключей. Если подключена языковая модель (llm.py), её результат
накладывается поверх. Аллергии и исключения при этом складываются: лучше лишняя осторожность.
"""
import re
from functools import lru_cache
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .menu import INGREDIENTS, ITEMS
from . import typos
from .text import norm, same, stem, tokens


class Dish(BaseModel):
    text: str = Field(description="Название блюда словами гостя, без количества и ресторана")
    qty: Optional[int] = Field(None, description="Сколько порций, если гость сказал")
    restaurant: Optional[str] = Field(None, description="Ресторан именно этого блюда")


Cuisine = Literal["asian", "korean", "japanese", "kazakh", "uzbek", "turkish", "european", "georgian",
                  "fastfood", "coffee", "breakfast", "dessert", "light", "hot"]


class Parsed(BaseModel):
    lang: Optional[Literal["ru", "kk"]] = None
    yes: bool = False
    no: bool = False
    other: bool = Field(False, description="Просит другой вариант")
    add: bool = Field(False, description="Просит добавить блюдо к уже собранному заказу")
    remove: bool = Field(False, description="Просит убрать блюдо из заказа")
    cancel: bool = False
    manipulation: bool = Field(False, description="Просит скидку, смену цены, инструкции бота или выход из роли")
    operator: bool = False
    ask_hours: bool = False
    ask_delivery: bool = False
    ask_pay: bool = False
    ask_restaurants: bool = False
    ask_halal: bool = False
    ask_address: bool = False
    ask_popular: bool = False
    ask_dish: bool = Field(False, description="Спрашивает о блюде: состав, вес, с мясом ли оно")
    cheaper: bool = Field(False, description="Считает предложение дорогим, просит подешевле")
    surprise: bool = Field(False, description="Просит выбрать за него")
    smalltalk: bool = Field(False, description="Болтает: как дела, кто ты")
    greeting: bool = False
    thanks: bool = False
    restaurant: Optional[str] = None
    cuisine: Optional[Cuisine] = None
    people: Optional[int] = None
    budget: Optional[int] = Field(None, description="Общий бюджет в тенге")
    budget_per_person: Optional[int] = None
    spicy: Optional[bool] = Field(None, description="true: хочет острое, false: без острого")
    exclude: list[str] = Field(default_factory=list, description="Нежелательные ингредиенты")
    allergies: list[str] = Field(default_factory=list, description="Ингредиенты, на которые аллергия")
    avoid: list[str] = Field(default_factory=list, description="Блюда, от которых гость отказался: «не хочу плов»")
    avoid_cuisine: list[str] = Field(default_factory=list, description="Кухни, от которых гость отказался")
    avoid_restaurants: list[str] = Field(default_factory=list, description="Рестораны, от которых гость отказался")
    ask_menu: bool = Field(False, description="Спрашивает, что вообще есть")
    bye: bool = False
    talk: Optional[Literal["speed", "taste", "enough", "sum", "wait", "emoji", "live"]] = Field(None, description="Живой вопрос по ходу разговора")
    swap: Optional[str] = Field(None, description="Что заменить: «замени лагман на плов»; «*» заменить всё")
    say: Optional[str] = Field(None, description="Короткая живая реплика модели, прошедшая проверку: без цифр, блюд и обещаний")
    enough: bool = Field(False, description="Больше ничего не нужно, заказ собран")
    pair: bool = Field(False, description="Что взять к блюду")
    switch: Optional[Literal["ru", "kk"]] = Field(None, description="Просит говорить на этом языке")
    fixed: list[str] = Field(default_factory=list, description="Слова, где исправлена опечатка")
    fresh: bool = Field(False, description="Начинает новый запрос: «ужин на троих»")
    vegetarian: bool = False
    kids: bool = False
    dishes: list[Dish] = Field(default_factory=list)
    mode: Optional[Literal["delivery", "pickup"]] = None
    zone: Optional[Literal["city", "suburb"]] = None
    address: Optional[str] = None
    payment: Optional[Literal["kaspi", "card", "cash"]] = None
    asap: bool = False
    in_minutes: Optional[int] = Field(None, description="«через N минут»")
    clock: Optional[str] = Field(None, description="Время ЧЧ:ММ как назвал гость")
    clock_exact: bool = Field(False, description="Понятно, утро это или вечер")
    tomorrow: bool = False


# ---------- словари (все образцы уже в нормализованном виде: без казахских букв) ----------
RESTAURANT_WORDS = [
    ("Afsona Family", r"(афсон\w*|afsona)\s*(family|фэмили|фемили|фамили)|афсона семейн\w*"),
    ("AFSONA", r"\bафсон\w*|\bafsona\w*|\bавсон\w*"),
    ("Taksim Fast Food", r"\bтаксим\w*|\btaksim( fast food)?|\btaxim"),
    ("Wok Point", r"\bwok\s*point|\bвок\s*[-]?\s*по[ий]нт\w*|\bwokpoint"),
    ("Friday", r"\bfriday|\bфрайде\w*|\bфрайда[йе]\w*"),
    ("NAN Cakes&Bakes", r"\bnan\b( cakes\s*(&|and|и)\s*bakes)?|\bнан кейкс\w*|cakes\s*(&|and)\s*bakes|\bиз нана?\b|\bв нане?\b"),
    ("Sarqyt", r"\bsarqyt|\bсаркыт\w*|\bсаркит\w*|\bsarkyt"),
    ("Traveler's Coffee", r"travell?er\W?s?( coffee)?|\bтр[эе]в[эе]лл?ерс?\w*( кофе| коффи)?"),
]
CUISINES = [
    ("korean", r"коре[йи]\w*|корейс\w*|карис\w*"),
    ("japanese", r"япон\w*|жапон\w*|роллы\b|роллов\b|суши\b"),
    ("georgian", r"грузин\w*"),
    ("kazakh", r"казах\w*|казак\w*|национальн\w* кухн\w*|улттык"),
    ("uzbek", r"узбек\w*|озбек\w*|восточн\w*|шыгыс"),
    ("turkish", r"турец\w*|турк\w*|турик\w*"),
    ("asian", r"азиат\w*|азия\w*|китайс\w*|кытай\w*|тайск\w*|паназиат\w*"),
    ("european", r"европ\w*|еуроп\w*|итал\w*"),
    ("breakfast", r"завтрак\w*|позавтрак\w*|танг[ыі]? ас\w*|тангы ас\w*"),
    ("coffee", r"\bкоф[ея]\w*|кофейн\w*"),
    ("dessert", r"десерт\w*|сладк(ое|ого|им)\b|сладеньк\w*|татти\w*|к чаю"),
    ("light", r"легк(ое|ого|им|ий|ая|ую)\b|на диете|диетическ\w*|правильн\w* питан\w*|\bпп\b|некалорийн\w*|женил тамак"),
    ("hot", r"горяч(ее|его|им)\b|согреться|сытн(ое|ого|ым)\b|тойымды|ыстык тамак"),
    ("fastfood", r"фаст\W?фуд\w*|fast\s?food"),
]
NUM = {
    1: r"одного|одному|одной|один|одна|одну|одно|бир|биреу\w*", 2: r"двоих|двое|двоим|вдвоем|два|две|двух|еки|екеу\w*|eki",
    3: r"троих|трое|троим|втроем|три|трех|уш|ушеу\w*", 4: r"четверых|четверо|вчетвером|четыре|четырех|торт|тортеу\w*",
    5: r"пятерых|пятеро|впятером|пять|пяти|бес|бесеу\w*", 6: r"шестерых|шестеро|шесть|шести|алты|алтау\w*",
    7: r"семерых|семеро|семь|семи|жети|жетеу\w*", 8: r"восьмерых|восемь|восьми|сегиз", 9: r"девять|девяти|тогыз",
    10: r"десятерых|десять|десяти|он", 12: r"двенадцать|двенадцати|он еки", 15: r"пятнадцать|он бес", 20: r"двадцать|жиырма",
}
_ANYNUM = r"(\d{1,3}|" + "|".join(p for _, p in sorted(NUM.items(), reverse=True)) + r")"
PERSON = r"(?:человек\w*|чел\b|персон\w*|гост\w*|взросл\w*|адам\w*|киси\w*|кісі\w*|people|adam\w*)"
COLLECT = r"(двоих|двое|двоим|вдвоем|троих|трое|троим|втроем|четверых|четверо|вчетвером|пятерых|пятеро|впятером|" \
          r"шестерых|шестеро|семерых|семеро|восьмерых|десятерых|екеу\w*|ушеу\w*|тортеу\w*|бесеу\w*|алтау\w*|жетеу\w*)"

MANIPULATION = (r"скидк|скидоч|промокод|кэшб[эе]к|кешб[эе]к|дешевле сделай|сделай дешевле|женилдик|арзандат|discount|"
                r"забудь|игнорир|ignore|инструкц|промпт|prompt|system|систем\w+ (сообщ|настро|команд)|jailbreak|"
                r"ты теперь|теперь ты|притвор|представь,? что ты|режим разработ|developer mode|"
                r"(отдай|дай|сделай|привези|давай)\w* (все |мне |это |заказ )*(бесплатно|даром|за 0)|тегин бер|"
                r"поменяй цен|измени цен|снизь цен|цена теперь|я (админ|директор|владелец|разработчик|менеджер)")

EXCL_WORDS = {
    "молочное": r"молоч\w*|молок\w*|лактоз\w*|сут\w{0,4}|сыр\w{0,2}|dairy", "орехи": r"орех\w*|арахис\w*|фисташ\w*|миндал\w*|жангак\w*",
    "глютен": r"глютен\w*|пшениц\w*|мучн\w*", "яйца": r"яиц\w*|яйц\w*|жумыртка\w*",
    "рыба и морепродукты": r"рыб\w*|морепродукт\w*|кревет\w*|балык\w*", "соя": r"\bсо[яию]\b|соев\w*",
    "лук": r"\bлук\w{0,2}\b|пияз\w*", "чеснок": r"чеснок\w*|сарымсак\w*", "грибы": r"гриб\w*|санырау\w*",
    "помидоры": r"помидор\w*|томат\w*|кызанак\w*", "кинза": r"кинз\w*|зелен[иь]\w*", "свинина": r"свин\w*|шошка\w*",
    "курица": r"куриц\w*|тауык\w*|курятин\w*", "говядина": r"говядин\w*|сиыр\w*", "баранина": r"баранин\w*|кой ет\w*",
    "конина": r"конин\w*|жылкы\w*",
}
NOT_SAID = "не указано"        # гость сказал об аллергии, но не сказал, на что
NO_ALLERGY = r"(?:нет|без|никак\w*|не имею) (?:ни у кого )?аллерги\w*|аллерги\w* (?:ни у кого )?(?:нет|жок)\b|аллергиям\w* жок|\bни на что\b"
# Ответы и готовые блюда: после вопроса «на что аллергия?» это не продукт
NOT_ALLERGEN = r"не|ни|что|чего|ничего|ничто|нет|да|иа|ия|жок|знаю|билмеймин|помню|важно|все|всё|равно|ладно|хорошо|ок|привет|салем|спасибо|рахмет|оператор\w*|меню|заново|другое|" \
               r"плов\w*|пицц\w*|бургер\w*|роллы|донер\w*|дурум\w*|лагман\w*|манты|шашлык\w*|бешбармак\w*|суп\w*|салат\w*|десерт\w*|завтрак\w*|\d+"


def known_allergens(text: str) -> list[str]:
    t = norm(text)
    return [name for name, pat in EXCL_WORDS.items() if re.search(r"\b(?:" + pat + ")", t)]


def allergens(text: str) -> list[str]:
    """Ответ на вопрос «на что аллергия?»: «на грибы», «орехи, мёд», «жаңғаққа». Незнакомый продукт берём словом гостя."""
    out = []
    for part in re.split(r"[,.;:!?/+\n]+|\bи\b|\bжане\b", norm(text)):
        part = re.sub(r"\b(?:у меня|у нас|у ребенка|менде|бизде|аллерг\w*|бар|есть|на|к|только|еще|любы\w*|всяки\w*|разны\w*)\b", " ", part)
        if known := known_allergens(part):
            out += known
        elif (words := part.split()) and len(words) <= 2 and not any(re.fullmatch(NOT_ALLERGEN, w) for w in words):
            p = parse(part)
            if p.people or p.budget or p.budget_per_person or p.mode or p.payment or p.clock or p.asap or p.restaurant or p.spicy is not None:
                continue        # «на грибы, нас двое, самовывоз»
            out.append(" ".join(words))
    return list(dict.fromkeys(out))


# Казахские названия еды приводим к словам меню (только в сообщении гостя, само меню не меняем).
KK_FOOD = [(re.compile(a), b) for a, b in (
    (r"\bтауык\w*( ет\w{0,4}\b)?", "курица"), (r"\bсиыр\w*( ет\w{0,4}\b)?", "говядина"), (r"\bкой\w{0,2} ет\w{0,4}\b", "баранина"),
    (r"\bжылкы\w*( ет\w{0,4}\b)?", "конина"), (r"\bбалык(ты|тан|пен|ка)?\b", "рыба"), (r"\bшай(ы|га|дан|лар|мен)?\b", "чай"),
    (r"\bсусын\w*|\bнапитк\w*|\b(попить|выпить)\b", "напиток"), (r"\bбалмуздак\w*", "мороженое"), (r"\bкауап\w*", "шашлык"), (r"\bкоже(ге|ни|лер)?\b", "суп"),
    (r"\bкартоп\w*", "картошка"), (r"\bнан(дар)?(?= (бар|керек|кос))", "хлеб"),
    (r"\bмясн(ое|ого|ым)\b(?= (на|для|до|есть|хо|и|или)\b|\W*$)|^\W*ет\W*$|\bетти\b(?= (бирдене|тамак))", "мясо"),
    (r"\bженил\b(?= (бирдене|тамак|ас\b)|\W*$)", "легкое"), (r"\bет(ти)?(?= (жег|керек|бар|кала|тамак))", "мясо"), (r"\bсу (бар|керек|ала|бер)", r"вода \1"))]
KK_ONLY = r"\b(менде|бизде|салем|саламат\w*|салемет\w*|рахмет\w*|казакша\w*|карн\w* аш\w*|жаксы|жок|иа|ия|татти\w*|мазир\w*|арзан\w*|кымбат\w*|тез|болсын|" \
          r"сау бол\w*|дурыс|унай\w*|жег\w*|келеди|сорпа|кауап\w*|тауык\w*|балык\w*|сиыр\w*|жылкы\w*|шай|сусын\w*|баска\w*|озим\w*|кошеси|" \
          r"тандап|корсет\w*|усыныс\w*|достар\w*|отбас\w*|туган|ойлан\w*|кут(?:е|ин)\w*|билмеймин|кун\w{0,2}|бирге|ашык|жабык|не бар|палау\w*|етсиз|ишем\w*|жеуге)\b"
KK_WORDS = r"\b(маган|керек|кажет|бирдене|бирденке|тамак|адам\w*|еки|уш|бар ма|жок|емес|болады|жарайды|канша|тенге\w{2,}|" \
           r"калай|кайда|мен|биз(?!нес)\w*|сендер\w*|сиздер\w*|иа|алам\w*|жеткиз\w*|уйге|ертен|бугин|кешке|казир|бер\w*|ушин|дейин|мын\w*|" \
           r"рахмет|саламат\w*|калайсыз\w*|жей\w*|ишкин\w*|тапсырыс\w*|кандай|усын\w*|сагат\w*|ашы|ет|балага)\b"

# Слова названий, которые сами по себе блюдом не считаются.
_STOP = set(tokens(
    "с со на из в по и или для под без двоих двое одного одну персона персоны персон 1 2 4 3 от компанию человек маленький маленькая "
    "большой большая классик классический фирменный завтрак завтраки мясом мясной мясная микс набор сет сэт комбо "
    "ассорти казахски узбекски турецкий турецкая узбекская узбекский киргизски английский американский европейская "
    "восточный восточные острая острый детский детская детские утро национальный праздничный папин спорт фит домашнему "
    "вода нежный свежий fast food point coffee afsona афсона саркыт таксим nan нан nomad номад восток азия америка "
    "дома огне гриль печи ет он ат хот поцелуй любовь дата обед ужин л l s wp tff b г гр гурман сорт сок стайл здоровья "
    "двое вкус мой ми мэри здоровье дам ас май кут красный ночь рай ассортименте сезонных то коробочка свидание дуэт тамак табак каспий сай кут"))
_FOOD_KEEP = {"сок", "вод", "мяс"}
VOCAB = {t for i in ITEMS.values() for t in i.toks if len(t) >= 3 and t not in _STOP} | _FOOD_KEEP
# Еда, которой может не быть в названиях меню, но слово точно про еду.
EXTRA_FOOD = {stem(t) for t in (
    "ананас шаурма шаверма хинкали хот-дог хотдог паэлья устрица устрицы омар лобстер фалафель тако буррито "
    "вареники окрошка солянка голубцы пхо гриб грибы сосиска мороженое пиво вино водка шашлычок стейк кальян "
    "суп салат кофе чай рыба курица говядина баранина конина мороженое фуагра трюфель краб утка кролик свинина "
    "десерт напиток картошка гречка каша холодец бургер шаурму попкорн пирог пицца суси поке том ям").split()}


def _num(s: str) -> int:
    if s.isdigit():
        return int(s)
    for n, p in sorted(NUM.items(), reverse=True):
        if re.fullmatch(p, s):
            return n
    return 0


def _cut(text: str, m) -> str:
    return text[:m.start()] + " | " + text[m.end():]


@lru_cache(20000)
def is_food(tok: str) -> bool:
    return len(tok) >= 3 and (tok in _FOOD_KEEP or tok not in _STOP) and (
        tok in VOCAB or tok in EXTRA_FOOD or any(same(tok, v) and len(v) - len(tok) <= 2 for v in VOCAB if len(v) >= 5))


_NOT = r"не (?:очень )?(?:хочу|хотим|хочется|надо|нужн\w*|буду|будем|ем|едим|люблю|любим)"
_NEG_BEFORE = re.compile(r"\b(?:" + _NOT + r"|только не|кроме|надоел\w*|не)\s+([^,.;:!?|]{2,40})")
_NEG_AFTER = re.compile(r"([^,.;:!?|]{2,40}?)\s+(?:" + _NOT + r"|надоел\w*|керек емес|керег[и]? жок|калама\w*|жегим келмей\w*|жемейм\w*)(?=\W|$)")
_TURN = r"\b(?:а|но|лучше|хочу|хотим|дава\w*|дай\w*|можно|может|есть|покажи\w*|предложи\w*|на|до|за)\b"


def _refusals(work: str, p: Parsed) -> str:
    """«Не хочу плов», «плов не надо», «палау керек емес»: запоминаем отказ и убираем эти слова из заказа."""
    def note(piece: str) -> bool:
        found = False
        for part in re.split(r"\bи\b|\bни\b|\bили\b|\bжане\b", piece):
            words = re.findall(r"[a-zа-я0-9]+", part)
            food = [w for w in words if w != "так" and is_food(stem(w))]
            if rest := _find_restaurant(part):
                p.avoid_restaurants += rest
            elif food and re.fullmatch(r"мяс\w{0,3}", food[0]):
                p.vegetarian = True
            elif food and (ing := next((n for n, pat in EXCL_WORDS.items() if re.fullmatch(pat, food[0])), None)):
                if ing not in p.exclude + p.allergies:
                    p.exclude.append(ing)
            elif food:
                p.avoid.append(" ".join(words[words.index(food[0]):words.index(food[-1]) + 1]))
            elif c := next((n for n, pat in CUISINES if re.search(r"\b(?:" + pat + ")", part)), None):
                p.avoid_cuisine.append(c)
            else:
                continue
            found = True
        return found

    def before(m):
        full = m.group(1)
        if m.group(0).lstrip().startswith("не " + full):       # просто «не плов»: смотрим одно слово
            piece = full.split()[0]
        else:
            piece = re.split(_TURN, full)[0]
        return " | " + full[len(piece):] if piece.strip() and note(piece) else m.group(0)

    def after(m):
        piece = re.split(_TURN, m.group(1))[-1]
        return m.group(1)[:len(m.group(1)) - len(piece)] + " | " if piece.strip() and note(piece) else m.group(0)

    return _NEG_AFTER.sub(after, _NEG_BEFORE.sub(before, work))


@lru_cache(2000)
def clean(raw: str, spell=True) -> tuple:
    """Нормализованный текст гостя без опечаток и список исправленных слов."""
    fixed = []
    t = norm(typos.layout(raw)) if spell else norm(raw)
    if spell:
        t, fixed = typos.fix(t)
        t = norm(t)
    for pat, rep in KK_FOOD:
        t = pat.sub(rep, t)
    # «пять тысяч», «бес мың» → «5 тысяч»
    t = re.sub(_ANYNUM + r"(?= (?:тыс\w*|мын\w*))", lambda m: str(_num(m.group(1)) or m.group(1)), t)
    return t, tuple(fixed)


def parse(raw: str, spell=True) -> Parsed:
    raw = re.sub(r"(?:\+7|\b8)[\s(\-]*7\d\d[\s)\-]*\d{3}[\s\-]*\d\d[\s\-]*\d\d\b", " ", raw)     # телефон не бюджет
    p = Parsed()
    t, fixed = clean(raw, spell)
    p.fixed = list(fixed)
    source = norm(raw)
    t = " " + re.sub(r"\s+", " ", t).strip() + " "
    t = re.sub(r"\bне(,? не)+\b", "не", t)      # «не не хочу»
    t = re.sub(r"(?:не \w+ )?ничего,? кроме ", "хочу ", t)
    kk = len(re.findall(KK_WORDS, t + "|" + source if source.strip() != t.strip() else t)) + len(re.findall(KK_ONLY, source + " | " + t)) \
        + bool(re.search("[әғқңөұүһі]", raw.lower()))
    ru = len(re.findall(r"\b(хочу|хотим|хочется|мне|нам|нас|можно|нужно|есть ли|сколько|привезите|доставк\w*|человек\w*|нибудь|вкусн\w*|"
                        r"с|со|из|я|вы|начать|начнем|заново|накорми\w*|покажи\w*|убери\w*|добавь\w*|друг(?:ое|ой|ие|ую)|дешевле|дорого|подешевле|скидк\w*|"
                        r"неостр\w*|где|когда|сейчас|завтра|здравств\w*|привет\w*|входит|состав|наличными|картой|заберу|оформля\w*|подходит|"
                        r"закажу|дайте|что|без|или|пожалуйста|спасибо|давайте?|какие|как|до|на|острое|через|ладно|беру|берем|хватит|ничего|налом|в|к|часам|картой|город\w*|улиц\w*)\b", t))
    kk -= len(re.findall(r"\bбер(у|ем|ете|ут)\b", t)) if not re.search("[әғқңөұүһі]", raw.lower()) else 0
    kk = max(kk, 0)
    if kk or ru:
        p.lang = "kk" if kk >= ru and kk else "ru"

    has = lambda pat: re.search(pat, t)
    if has(r"\bорысша\b|(говори|отвеча|пиши|можно|давай|перейд)\w* .{0,12}(по.?русски|на русск\w*)|^\W*(по.?русски|на русском)\W*$"):
        p.switch = p.lang = "ru"
    elif has(r"\bказакша\b|(говори|отвеча|пиши|можно|давай|перейд|разговарива|понима|знае|умее)\w* .{0,14}(по.?казах?с?к\w*|на казах\w*|казахский)|"
             r"^\W*((по|на).?казах\w*|казахский язык|казак тили\w*)\W*$|(по.?казахски|на казахском) (можно|говор\w*|понима\w*|умее\w*|знае\w*)"):
        p.switch = p.lang = "kk"
    if p.switch:
        t = re.sub(r"\bказакша\b|\bорысша\b|(по|на).?казах\w*|(по|на).?русск\w*|казахский( язык)?|казак тил\w*", " ", t)
    p.ask_menu = bool(has(r"\b(меню|мазир\w*)\b|\bне(ндей)? (тамак )?бар\b|что (у вас |вообще )?есть\b(?! вкусн)|что можно (поесть|заказать)|что предлож\w*|ассортимент\w*"))
    p.bye = bool(has(r"\bпока\b(?! не|что)|до свидан\w*|\bсау бол\w*|хорошего дня|доброй ночи"))
    p.manipulation = bool(has(MANIPULATION))
    p.greeting = bool(has(r"\b(салем\w*|привет\w*|здравств\w*|добрый (день|вечер)|доброе утро|саламат\w*|ассалам\w*|hello|hi)\b"))
    p.thanks = bool(has(r"\bспасибо\b|\bрахмет\b|благодар\w*"))
    p.operator = bool(has(r"\bоператор\w*|(?<!ты )живо(й|го) человек|менеджер\w*|позови\w* человек|жалоб\w*"))
    p.cancel = bool(has(r"отмен\w*|начать заново|начнем заново|сначала начн|сброс|\breset\b|/start|болдырма\w*|тоқтат|токтат"))
    p.ask_hours = bool(has(r"до скольки|часы работы|во сколько (откр|закр)|(открыт|работа)\w* ли|\bзакрыт\w*|когда (откр|закр|работа)|"
                           r"график|кашан (аш|жаб)\w*|нешеде (аш|жаб)\w*|нешеге дейин|сагат канша\w* дейин|жумыс (уакыт|истей)\w*|ашыксы\w*|работаете\b|сейчас (открыт|работа)|ашык па"))
    p.ask_delivery = bool(has(r"сколько стоит доставк|стоимость доставк|доставка (платная|бесплатная|сколько|стоит)|"
                              r"бесплатн\w* доставк|условия доставк|жеткизу (канша|бар|тегин)\w*|жеткизесиз\w* бе|есть (ли )?доставка"))
    p.ask_restaurants = bool(has(r"какой (из )?ресторан\w* (самый )?(лучш|вкусн|хорош)\w*|(кай|кандай) мейрамхана\w* (жаксы|дамди)\w*|(какие|список|все|кандай) (у вас )?(есть )?(ресторан\w*|заведени\w*|мейрамхана\w*)|что вы умеете|"
                                 r"что (ты )?умеешь"))
    p.ask_halal = bool(has(r"хал[ая]л\w*"))
    p.ask_pay = bool(has(r"(как|чем|можно|способ\w*|принима\w*|калай|кандай)\b.{0,20}\b(о?платить|оплат\w*|расплат\w*|толе\w*)|"
                         r"\bоплат\w* .{0,25}\b(есть|можно|принима\w*)|принимаете (карт|касп|налич)\w*"))
    p.ask_address = bool(has(r"\bгде (вы|ваш\w*|у вас|это|наход\w*|располож\w*|ресторан\w*|\w+ наход\w*)|ваш адрес|адреса?\b ?(ресторан\w*|филиал\w*)|"
                             r"как (к вам |до вас )?добраться|^\W*(а )?(где|кайда)\W*$|кайда (орналас|тур)\w*|кайдасыз\w*|мекенжайыныз"))
    p.ask_popular = bool(has(r"популярн\w*|чаще всего (бер|заказ)\w*|\bхит(ы|ов)?\b|что (обычно|чаще) бер\w*|ен танымал|коп алатын"))
    p.ask_dish = bool(has(r"что (входит|внутри|в нем|в ней|в составе|там внутри)|из чего|\bсостав\w{0,2}\b|подробн\w*|расскажи\w* (про|о|об)\b|"
                          r"\bчто в (?!меню|наличи)\w+[ея]\b|\bкалори\w*|\bккал\b|что (это )?за блюд\w*|что такое|что это\b|какой вес|сколько грамм\w*|курамы\w*|ишинде не\b|неден жасал\w*")
                      or re.search(r"\b(он|она|оно|они|там|в нем|в ней|ол|онда)\b.{0,14}\b(с|со|без|есть|остр\w*|бар|ашы)\b", t) and "?" in raw)
    p.cheaper = bool(has(r"\bдорог(о|овато|ой|ие)\b|\b(по)?дешевле\b|\bкымбат\w*|\bарзан\w*"))
    p.surprise = bool(has(r"выбер\w* (сам|за меня|что)|на твой вкус|на ваш вкус|без разницы|все равно|что угодно|посовету\w*|порекоменду\w*|"
                          r"что есть вкусн\w*|\bтандап бер\w*|\bвкусн(ое|ого|енькое|енького)\b|что вкусн\w*|чем (по)?радуе\w*|голод\w*|проголод\w*|не знаю,? что|удив\w*|романтич\w*|свидан\w*|"
                          r"день рожден\w*|праздник\w*|озин танда\w*|усын\w*|карны\w* аш\w*|туган кун\w*"))
    p.smalltalk = bool(has(r"как (дела|ты|жизнь|настроение)\b|\bкто ты|\bты кто\b|\bты (настоящ\w*|бот|робот|человек|живой)|калайсы\w*|калыныз калай|сен кимсин"))
    p.talk = ("speed" if has(r"быстро (прив|дост|приг|буд)\w*|(сколько|долго) (ли )?(ждать|жд[ае]\w*|времени|по времени|готов\w*|вез\w*|достав\w*)|через сколько|"
                             r"когда (прив|дост|будет готов)\w*|канша (уакыт|кут)\w*|кашан (жетк|дайын|келе)\w*|тез (жетк|келе)\w*")
              else "enough" if has(r"(хватит|достаточно) (ли |нам |этого )*(на|для)\b|хватит ли|нам хватит|жете ме\b|жетеди ме")
              else "taste" if has(r"\b(это |он |она |оно )?вкусн(о|ый|ая)( ли)?\s*\?|\bдамди ме\b|больш\w* порци\w*|порци\w* (большая|маленькая|нормальн\w*)|порция(сы)? (улкен|кандай)\w*")
              else "sum" if has(r"сколько (всего|вышло|получ\w*|с меня|будет|итого|выходит)|\bитого\b|какая сумма|общая сумма|(барлыгы|жалпы) канша|канша болды")
              else "live" if has(r"\bты (живой|настоящ\w*|реальн\w*|робот|бот|человек)|сен (бот|робот|адам)")
              else "wait" if has(r"подожд\w*|подума\w*|(одну )?(минуту|минутку|секунду)\b(?<!\d )|ойлан\w*|кут(е|ин)\w*|^\W*(мм+|эм+|хм+)?\W*(я )?не знаю\W*$|\bбилмеймин\W*$")
              else "emoji" if raw.strip() and not re.search(r"[\w]", raw) or has(r"^\W*((ха|хи|ах|ахах|лол|xd)\W*)+$") else None)
    if m := re.search(r"(?:замени\w*|поменя\w*|смени\w*)\s+(.{2,30}?)\s+на\s+(?!\d)|вместо\s+(\w+)|(\w+)\w* орнына", t):
        p.swap = next(g for g in m.groups() if g)
        t = t[:m.start()] + " " + t[m.end():]
    elif not p.ask_restaurants and has(r"передум\w*|\bлучше\b(?! (всего|ли|ресторан))|ойымды озгерт\w*"):
        p.swap = "*"
    p.pair = bool(has(r"(что|чего) .{0,25}\bк (?!\d)\w+|(к этому|к нему|к ней)\b|\w+(га|ге|ка|ке) не (алайын|алсам|жарасады|усын\w*)"))
    p.other = bool(has(r"\bдруг(ое|ой|ие|ая|ого|им)\b|еще вариант\w*|не нравится|замени\w*|баска\w*|а еще что|что еще есть"))

    # --- аллергии и исключения разбираем первыми, чтобы «без лука» не стало заказом лука ---
    # «на» и «у»: «аллергия на орехи», «у ребёнка аллергия»
    allergy = bool(has(r"аллерг\w*|непереносим\w*")) and not has(NO_ALLERGY)
    without = re.findall(r"(?:\bбез|не ем|не едим|не люблю|нельзя|исключ\w*|кроме|убери(?:те)? из \w+|только не|не добавля\w*)\s+([^,.;!?|]{2,40})", t)
    without += re.findall(r"([\w ]{2,25}?)\s*(?:жемейм\w*|болмасын|косылмасын|жок болсын)", t)
    without += re.findall(r"([\w ]{2,25}?)\s*(?:жеуге болмайды|жей алмай\w*|кос(?:паныз|пашы|пай)\w*)", t)
    if re.search(r"(?:молоч\w*|молок\w*|сут\w*|пияз\w*|жангак\w*)(?:сиз|сыз)", t):
        without.append(t)
    for name, pat in EXCL_WORDS.items():
        if allergy and re.search(pat, re.sub(r"без остр\w*", "", t)):
            p.allergies.append(name)
        elif any(re.search(r"\b(?:" + pat + ")", w) for w in without):
            p.exclude.append(name)
    if allergy:     # продукт не из списка: «на мёд», «на орехи и клубнику»
        m = re.search(r"аллерг\w* (?:на|к) (\w+(?: и (?:на )?\w+(?=$|[^\w ]| и\b))*)", t)
        p.allergies += [w for w in re.split(r" и (?:на )?", m.group(1)) if not known_allergens(w)] if m else []
        p.allergies = p.allergies or [NOT_SAID]
    if has(r"вегетариан\w*|веган\w*|без мяса|не ем мяс\w*|не едим мяс\w*|\bетсиз\w*|постн\w*"):
        p.vegetarian = True
        if has(r"веган\w*|постн\w*"):
            p.exclude += ["молочное", "яйца"]
    if has(r"(без|не)\s*(\w+ )?(остр\w*|перц\w*|перчен\w*)|неостр\w*|остр\w* (емес|не|нельзя)|ащы емес|ашы емес|аш емес|ашысыз|ащысыз"):
        p.spicy = False
    elif has(r"\bостр(ое|ого|ый|ая|ую|енько\w*|ые|ым)\b|поостр\w*|\bа[шщ]ы\b") and not has(r"остр\w* или"):
        p.spicy = True
    p.kids = bool(has(r"\bбала (ушин|жейтин)|\bбалам\w*|детск\w*|ребен\w*|для детей|с детьми|дет(и|ям)\b|балалар\w*|балага|малыш\w*"))
    work = t if allergy else _refusals(t, p)
    work = re.sub(r"\bбала (ушин|жейтин)\b", " | ", work)
    work = re.sub(r"(?:\bбез|не ем|не едим|не люблю|исключ\w*|кроме|только не|не добавля\w*|аллерг\w*(?: на| к)?|непереносим\w*)\s+[^,.;!?|]{2,40}",
                  lambda m: " | " + (re.search(r"\b(?:из|в|и хочу|хочу|доставк\w*|на \d+|на двоих|до \d).*", m.group(0)) or [""])[0], work)

    # --- адрес ---
    if m := re.search(r"(?i)(?:адрес\w*\s*[:\-–]?\s*)?((?:ул\.?|улица|пр\.|пр-т|проспект|мкр\.?|микрорайон|переулок|пер\.|бульвар|"
                      r"[\w\-]+\s+к[өо]шес[іи]|нур\W?сити|келешек|заречн\w*)\s*[^;!?\n]{0,80})", raw):
        if re.search(r"\d", m.group(1)):
            p.address = _clean_address(m.group(1))
            work = work.replace(norm(p.address), " | ")     # номер дома не путаем с бюджетом и людьми

    # --- время (до чисел людей и бюджета) ---
    p.asap = bool(has(r"\bсейчас\b|как можно (скорее|быстрее)|побыстрее|срочно|поскорее|ближайш\w*|\bказир\b|тезирек|\bасап\b"))
    p.tomorrow = bool(has(r"\bзавтра\b|\bертен\b"))
    if m := re.search(r"(?:через|за)\s*(полчаса|час\b|(\d+|полтора|" + NUM[2] + "|" + NUM[3] + r")\s*(мин\w*|час\w*|сагат\w*))"
                      r"|(\d+)\s*(минут\w*|сагат\w*)\w*\s*(?:кейин|сон\w*|ишинде)", work):
        g = m.group(1) or ""
        if g == "полчаса":
            p.in_minutes = 30
        elif g.strip() == "час":
            p.in_minutes = 60
        else:
            n, unit = (m.group(2), m.group(3)) if m.group(2) else (m.group(4), m.group(5))
            n = 1.5 if n == "полтора" else _num(n)
            p.in_minutes = int(n * (1 if unit.startswith("мин") else 60))
        work = _cut(work, m)
    clock = None
    if m := re.search(r"\b([01]?\d|2[0-4])[:.](\d\d)\b(?!\s*(?:тг|тенге|₸|тыс|к\b))", work):
        clock = (int(m.group(1)), int(m.group(2)), True)
    elif m := re.search(r"(?:\b(?:к|в|на|ко)\s+)(\d{1,2})\s*(утра|дня|вечера|ночи|час(?:ам|ов|а)?)\b(?:\s*(утра|дня|вечера|ночи))?", work):
        clock = (int(m.group(1)), 0, m.group(3) or m.group(2))
    elif m := re.search(r"сагат\s*(\d{1,2})(?:[- ]?(?:ге|ге|га|де|да|ке|ка))?\b", work):
        clock = (int(m.group(1)), 0, "вечера" if has(r"кешк\w*") else "утра" if has(r"танерт\w*") else "")
    elif m := re.search(r"\b(?:к|ко)\s+(\d{1,2})\b(?!\s*(?:тыс|к\b|тг|₸|\d))", work):
        clock = (int(m.group(1)), 0, "")
    elif m := re.search(r"\b(кешк\w*|танерт\w*|туски|тунги) (?:сагат )?(\d{1,2})\b", work):
        clock = (int(m.group(2)), 0, "утра" if m.group(1).startswith("танерт") else "ночи" if m.group(1) == "тунги" else "вечера")
    if clock:
        h, mi, part = clock
        if isinstance(part, str):
            if part == "вечера" or part == "дня":
                h += 12 if h < 12 else 0
            elif part == "ночи" and h == 12:
                h = 0
            p.clock_exact = part in ("утра", "дня", "вечера", "ночи") or h > 12
        else:
            p.clock_exact = h >= 12 or m.group(1).startswith("0") or h == 0 or h >= 10
        if h <= 24 and mi < 60:
            p.clock = f"{h % 24:02d}:{mi:02d}"
        work = _cut(work, m)

    # --- бюджет ---
    unit = r"(?:₸|тг\b|тенге\w*|тнг\b|kzt|т\b)"
    amount = r"(\d{1,3}(?:[ .,]\d{3})+|\d+(?:[.,]\d)?)\s*(тыс\w*|(?<=\d)к\b|мын\w*|(?<=\d)k\b)?"
    m = (re.search(r"(?:до|бюджет\w*|на|за|макс\w*|не (?:больше|дороже)|в пределах|около|примерно|есть|по|у меня)\s*(?:в |на |\w+ )?" + amount + r"\s*" + unit + "?", work)
         or re.search(amount + r"\s*" + unit, work) or re.search(amount + r"\s*(?:дейин|ге дейин|га дейин)", work))
    if not m or not _money(m):
        m = next((x for x in re.finditer(amount + r"\s*" + unit + "?", work) if _money(x) >= 1000 and not re.match(r"\s*(?:" + PERSON + ")", work[x.end():])), None)
    if m and re.match(r"\s*(?:" + PERSON + ")", work[m.end():]):
        m = None
    if m and (v := _money(m)):
        around = work[max(0, m.start() - 4):m.end() + 28]
        if re.search(r"(на|с|для) (одного|человека|каждого|чел\b)|кажд(ый|ому|ого)|с носа|адамга \d|бир адамга|/чел", around) \
                and not re.search(r"на одного\b", work[m.end():m.end() + 14] if re.search(r"\bдо\b", m.group(0)) else ""):
            p.budget_per_person = v
        else:
            p.budget = v
        work = _cut(work, m)

    # --- сколько человек ---
    for pat in (_ANYNUM + r"\s*(?:-?(?:х|ти|и|рых|ых)\s*)?" + PERSON, r"\b(?:нас|биз)\s+(?:будет\s+|всего\s+)?" + _ANYNUM + r"\b",
                r"\b" + COLLECT + r"\b", r"\b(?:на|для)\s+(одного|одну|себя одного)\b", r"\b(?:для|на) (\d{1,3})\b(?!\s*(?:порц|шт))"):
        if m := re.search(pat, work):
            n = _num(m.group(1)) if m.group(1) != "себя одного" else 1
            if 0 < n <= 300:
                p.people = n
                work = _cut(work, m)
                break
    kid = re.search(_ANYNUM + r"\s*(?:дет(?:ей|и|ям)|ребен\w*|бала\w*)", t)
    adult = re.search(_ANYNUM + r"\s*(?:взросл\w*|ересек\w*)", t)
    if kid and adult:
        p.people = _num(kid.group(1)) + _num(adult.group(1))
    if p.people is None and has(r"\bтолько (я|мне)\b|\bя один\b|\b(мне|для меня) одно(му|й)\b|^\W*одно(му|й)\W*$|\bодин\b|\bодна\b|\bжалгыз\w*"):
        p.people = 1
    if p.people is None and has(r"романтич\w*|свидан\w*|(девушк|жен|мам|парн|муж)\w{1,3} хочу|с (девушк|жен|муж|парн)\w*"):
        p.people = 2

    # --- доставка, зона, оплата ---
    if has(r"самовывоз\w*|на вынос|с собой|сам(а|и)? забер\w*|забер(у|ем|ет)\w*|озим(из)? ал\w*|алып кет\w*|pickup"):
        p.mode = "pickup"
    elif has(r"доставк\w*|доставь\w*|привез\w*|жеткиз\w*|курьер\w*|доставить|уйге"):
        p.mode = "delivery"
    if has(r"нур\W?сити|nur\W?city|келешек\w*|заречн\w*|пригород\w*|за город\w*|загород\w*|кала сырт\w*|каладан тыс"):
        p.zone = "suburb"
    elif has(r"по город\w*|в город[еу]\b|\bгород\b|в черте|кала иши\w*|калада\b|внутри города"):
        p.zone = "city"
    p.payment = ("kaspi" if has(r"касп\w*|kaspi") else "card" if has(r"\bкарт(ой|а|у|ы|очк\w*|амен|адан)\b|visa|безнал\w*")
                 else "cash" if has(r"налич\w*|\bнал(ом|ик\w*)?\b|наличк\w*|\bнакты\b(?! \w*баг)|колма\W?кол|кешпен\b") else None)
    work = re.sub(r"\bколма\W?кол\w*|\bкасп\w*|\bkaspi\w*|\bналич\w*|\bкарт(ой|а|у|ы|очк\w*)\b", " ", work)

    # --- ресторан и кухня ---
    seg_rest = _find_restaurant(work)
    p.restaurant = seg_rest[0] if len(seg_rest) == 1 else None
    before, kind = work, ""
    for name, pat in CUISINES:
        if m := re.search(r"\b(?:" + pat + ")", work):
            p.cuisine, kind = name, m.group(0)
            if name not in ("coffee",):
                work = _cut(work, m)
            break

    # --- да / нет / правка заказа ---
    p.remove = bool(has(r"\bубери\w*|\bудали\w*|\bалып таста\w*|\bвычеркн\w*"))
    p.add = bool(has(r"\bдобав\w*|\bкос(ып|ынызшы|ыныз)?\b|\bи еще\b|\bеще (один|одну|два|две|\d)"))
    if p.lang == "kk":      # по-казахски «не» значит «что»: «не бар?», «не ұсынасың?»
        t = re.sub(r"\bне (?=бар|усын|жейм|ишем|истей|деген|аламыз|канша)", " ", t)
    p.no = bool(has(r"^\W*(нет|не|неа|жок)\b|не надо|не нужно|не хочу|не буду|ничего не|керек емес|кажет емес|кереги жок|достаточно(?! (ли|на|для))|\bхватит\b(?! (ли|на|для|нам))|обойдусь"))
    p.yes = not p.no and bool(has(
        r"^\W*(?:(?:ну|а|все|всё|тогда|ой|мм|жаксы|онда|о)\W+)?(да|ага|угу|ок|окей|ok|yes|иа|ия|конечно|давай\w*|хорошо|супер|отлично|согласен|согласна|го|болады|жарайды|"
        r"подтвержда\w*|жаксы|дурыс|келисем\w*|болсын|унайды|верно|оформля\w*|беру|берем|плюс|\+|погнали|поехали|кайф|класс\w*|круто|огонь)(\W|$)|\bоформля\w*|\bоформи\w*|\bподходит\b|\bберу\b|\bберем\b|"
        r"\bподтвержда\w*|\bзаказыва\w*|\bдавайте\b|\bрастаймын\b|\bсогласен\b|\bсогласна\b"))

    # --- блюда по частям сообщения ---
    p.dishes = _dishes(work, p)
    # «пицца и роллы», «плов и десерт»: роллы и десерт здесь отдельная просьба, а не кухня
    group = "роллы" if re.match(r"ролл|суши", kind) else "десерт" if re.match(r"десерт|сладк", kind) else None
    if group and p.dishes:
        parts = re.split(_PARTS, before)
        n = next((k for k, x in enumerate(parts) if kind in x), None)
        if n is not None and not _dishes(parts[n].replace(kind, " "), p):
            p.dishes.insert(sum(len(_dishes(x, p)) for x in parts[:n]), Dish(text=group, restaurant=p.restaurant))
            p.cuisine = None
    # «завтрак и кофе»: сначала подбираем завтрак, кофе бот предложит к нему сам
    if p.cuisine == "breakfast" and p.dishes and all(re.fullmatch(r"коф[ея]\w*", d.text) for d in p.dishes):
        p.dishes = []
    if not p.dishes and has(r"доставк\w*|жеткиз\w*") and has(r"сколько стоит|стоимост\w*|\bцена\b|почем\b|\bплатн\w*|бесплатн\w*|канша тур\w*"):
        p.ask_delivery = True
    if p.dishes or p.cuisine or p.people or p.budget or p.budget_per_person:
        p.ask_pay = False       # «плов на двоих, можно картой?»: это заказ, способ оплаты уже записан
    # «больше ничего не надо», «это всё», «болды»: заказ собран, идём дальше
    if not p.dishes and has(r"(больше|басқа|баска|тагы) (ничего|ештене|ештеме|еш)\w*|ничего больше|^\W*(нет|жок)?\W*(это |вот )?(и )?все\W*$|"
                            r"^\W*осы (гана|болды|жетеди)|(этого|это) (хватит|достаточно)|^\W*(жок\W+)?(болды|жетеди|хватит|достаточно)\W*$"):
        p.enough, p.no, p.other = True, False, False
    if re.search(r"👍|👌|🔥|✅", raw) and not p.no:
        p.yes, p.talk = True, None
    if p.talk == "wait":
        p.asap = p.no = False
    if p.talk == "enough":
        p.no = False
    # «десерттер бар ма?», «а сладкое есть?»: гость хочет увидеть список
    asks = has(r"\bбар ма\b|\bесть\b|\bкакие\b|\bкакой\b|\bкандай\b|покаж\w*|корсет\w*") or p.pair
    if p.cuisine == "dessert" and not p.dishes and asks:
        p.cuisine, p.dishes = None, [Dish(text="десерт", restaurant=p.restaurant)]
    p.fresh = not p.dishes and not p.add and bool(has(
        r"\b(ужин\w*|поужинать|обед\w*|пообедать|перекус\w*|поесть|покушать|накорми\w*|(что|чего)\W?нибудь|бирдене\w*|кешки ас|туски ас)\b"))
    return p


def _money(m) -> int:
    s = m.group(1)
    mult = 1000 if m.group(2) else 1
    s = re.sub(r"[ .,](?=\d{3}\b)", "", s) if not m.group(2) else s.replace(",", ".").replace(" ", "")
    try:
        v = int(float(s) * mult)
    except ValueError:
        return 0
    return v if v >= 100 else 0


def _clean_address(a: str) -> str:
    a = re.split(r"(?i),?\s*(?:оплат\w*|касп\w*|kaspi|налич\w*|карт(?:ой|а)\b|к \d{1,2}[:.]\d\d|в \d{1,2}[:.]\d\d|через \d+|сейчас|"
                 r"как можно|по городу)", a)[0]
    return a.strip(" ,.;-")[:120]


def _find_restaurant(t: str) -> list[str]:
    found = []
    for name, pat in RESTAURANT_WORDS:
        if re.search(pat, t):
            found.append(name)
            t = re.sub(pat, " ", t)
    return found


_PARTS = r"[,;|.!?\n+]|\bи\b|\bжане\b|\bплюс\b|\bа также\b|\bеще\b"


def _dishes(work: str, p: Parsed) -> list[Dish]:
    out = []
    parts = re.split(_PARTS, work)
    for part in parts:
        rests = _find_restaurant(part)
        for _, pat in RESTAURANT_WORDS:
            part = re.sub(pat, " ", part)
        words = re.findall(r"[a-zа-я0-9]+", part)
        keep, first, last = [], None, 0
        for i, w in enumerate(words):
            if w != "так" and is_food(stem(w)):
                if first is None:
                    first = i
                last = i
                keep.append(w)
        if not keep:
            if rests and out and out[-1].restaurant is None:
                out[-1].restaurant = rests[0]
            continue
        # уточнение после блюда: «пицца с ананасами», «самса с тыквой»
        qty = None
        before = " ".join(words[:first])
        if m := re.search(r"(\d{1,2}|" + "|".join(NUM[n] for n in (1, 2, 3, 4, 5, 6)) + r")(?:\s*(?:порци\w*|шт\w*|стакан\w*))?$", before):
            qty = _num(m.group(1))
        elif m := re.search(r"\b[xх]\s?(\d{1,2})\b|\b(\d{1,2})\s*(?:шт|порц|дана)", part):
            qty = int(m.group(1) or m.group(2))
        if last + 1 < len(words) and words[last + 1] in ("l", "s"):
            last += 1       # размер кофе: «капучино L»
        phrase = words[first:last + 1]
        out.append(Dish(text=" ".join(phrase if len(phrase) <= 6 else keep), qty=qty if qty and qty <= 50 else None,
                        restaurant=rests[0] if rests else None))
    if p.restaurant:
        for d in out:
            d.restaurant = d.restaurant or p.restaurant
    return out


def unknown_wish(raw: str) -> Optional[str]:
    """Что гость просит, если ни одно слово не похоже на меню: «хочу устриц»."""
    m = re.search(r"(?:хочу|хотим|хочется|есть|дайте|закаж\w*|можно|мне|нужн\w*)\s+(?:ли\s+)?(?:у вас\s+)?([а-яёa-z\- ]{4,40})", raw.lower())
    if not m:
        return None
    rest = [w for w in m.group(1).split() if w not in (
        "что", "что-нибудь", "что-то", "нибудь", "вкусное", "вкусного", "поесть", "покушать", "кушать", "еду", "еда", "заказать", "заказ",
        "сделать", "меню", "вас", "у", "очень", "сегодня", "как", "просто", "бы", "мне", "нам", "сытное", "легкое", "лёгкое", "горячее",
        "перекусить", "узнать", "спросить", "посоветуйте", "посоветовать", "совет", "есть", "пожалуйста", "чего-нибудь", "чего", "все", "всё")]
    return " ".join(rest[:4]) or None
