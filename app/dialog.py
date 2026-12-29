"""Сценарий диалога: от первой фразы до заказа у оператора.

Состояние гостя: обычный словарь, его хранит store.py. Тексты собираются из шаблонов,
а блюда и цены подставляются из базы. От языковой модели гость видит только
короткую реплику на болтовню, и лишь если в ней нет чисел, блюд и обещаний.
"""
import random
import re
from datetime import datetime, timedelta

from . import planner, schedule
from .menu import COURIER_FROM, FREE_FROM, ITEMS, MISMATCH, RESTAURANTS
from .nlu import NO_ALLERGY, NOT_SAID, Dish, Parsed, _clean_address, allergens, clean, known_allergens, parse, unknown_wish
from .planner import CUISINE_KK, CUISINE_MAP, CUISINE_NAME, Prefs, by_restaurant, total
from .text import money, norm

EMPTY_ORDER = {"mode": None, "zone": None, "address": None, "time": None, "payment": None, "branch": None}
ING_KK = {"молочное": "сүт өнімдері", "орехи": "жаңғақ", "глютен": "глютен", "яйца": "жұмыртқа", "рыба и морепродукты": "балық және теңіз өнімдері",
          "соя": "соя", "лук": "пияз", "чеснок": "сарымсақ", "грибы": "саңырауқұлақ", "помидоры": "қызанақ", "кинза": "кинза",
          "свинина": "шошқа еті", "курица": "тауық еті", "говядина": "сиыр еті", "баранина": "қой еті", "конина": "жылқы еті", "острое": "ащы"}
PAY = {"kaspi": ("Kaspi", "Kaspi"), "card": ("картой", "картамен"), "cash": ("наличными", "қолма-қол")}


def new_state() -> dict:
    return {"lang": "ru", "stage": "start", "prefs": {}, "cart": {}, "options": [], "order": dict(EMPTY_ORDER),
            "asked": [], "shown": [], "upsell": None, "upsell_done": False, "queue": []}


class Bot:
    """Обрабатывает одно сообщение. events: что записать в панель (заказ, запрос, «не нашли»)."""

    def __init__(self, state: dict, now: datetime):
        self.s, self.now, self.events = state, now, []
        self.raw = self.note = ""       # note: как записать сообщение для оператора, если одной фразы гостя мало

    # ------------------------------------------------------------ мелочи
    def t(self, ru: str, kk: str) -> str:
        return kk if self.s["lang"] == "kk" else ru

    def log(self, kind: str, **data):
        self.events.append({"kind": kind, **data})

    @property
    def prefs(self) -> Prefs:
        return Prefs(**self.s["prefs"])

    def setp(self, **kw):
        self.s["prefs"].update(kw)

    def ing(self, name: str) -> str:
        return self.t(name, ING_KK.get(name, name))

    def lines(self, cart: dict, bullet="• ") -> str:
        multi = len(by_restaurant(cart)) > 1
        out = []
        for r in by_restaurant(cart):
            if multi:
                out.append(f"*{r}*")
            for k, q in cart.items():
                i = ITEMS[k]
                if i.restaurant != r:
                    continue
                size = f" ({i.portion})" if i.portion and any(j.name == i.name and j.id != i.id and j.restaurant == r for j in ITEMS.values()) else ""
                out.append(f"{bullet}{i.title}{size}" + (f" × {q} = {money(i.price * q)}" if q > 1 else f" — {money(i.price)}"))
        return "\n".join(out)

    def rests(self) -> list[str]:
        return list(by_restaurant(self.s["cart"]))

    def warnings(self, cart: dict) -> str:
        """Честные оговорки по составу и остроте."""
        p, out = self.prefs, []
        items = [ITEMS[k] for k in cart]
        if p.spicy is False:
            served = [i.title for i in items if "перц" in i.spicy_note or "пикантн" in i.spicy_note or "остр" in i.spicy_note]
            if served:
                out.append(self.t(f"⚠️ {', '.join(served)}: блюдо неострое, но к нему подают острый перец или вкус пикантный. Попрошу оператора учесть.",
                                  f"⚠️ {', '.join(served)}: ащы емес, бірақ қасына ащы бұрыш берілуі мүмкін. Операторға ескертемін."))
        if p.allergies == [NOT_SAID]:
            out.append(self.t("⚠️ Вы написали про аллергию, но не сказали, на что. Напишите продукт, и я уберу блюда с ним. Для оператора я это записал.",
                              "⚠️ Аллергия туралы жаздыңыз, бірақ неге екенін айтпадыңыз. Өнімді жазыңыз, ондай тағамды алып тастаймын. Оператор үшін жазып қойдым."))
        elif p.allergies:
            names = ", ".join(self.ing(a) for a in p.allergies)
            out.append(self.t(f"⚠️ Аллергия ({names}): в описании этого нет, но полного состава у меня нет, гарантировать не могу. Записал это для оператора. До еды обязательно уточните состав в самом ресторане.",
                              f"⚠️ Аллергия ({names}): сипаттамада жоқ, бірақ толық құрамын білмеймін, кепілдік бере алмаймын. Оператор үшін жазып қойдым. Тамақтанар алдында құрамын мейрамхананың өзінен міндетті түрде нақтылаңыз."))
        elif p.restricted:
            out.append(self.t("Подобрал по описаниям блюд. Соусы и специи там указаны не всегда, оператор уточнит на кухне.",
                              "Тағам сипаттамасы бойынша таңдадым. Тұздықтар мен дәмдеуіштер толық жазылмаған, оператор нақтылайды."))
        bad = [i.title for i in items if i.id in MISMATCH]
        if bad:
            out.append(self.t(f"⚠️ {', '.join(bad)}: на сайте название и описание расходятся, состав уточнит оператор.",
                              f"⚠️ {', '.join(bad)}: сайтта атауы мен сипаттамасы сәйкес емес, құрамын оператор нақтылайды."))
        return "\n".join(out)

    # ------------------------------------------------------------ вход
    def handle(self, raw: str, parsed: Parsed | None = None) -> str:
        raw = (raw or "").strip()[:1000]
        p = parsed or parse(raw)
        s = self.s
        if p.lang:
            s["lang"] = p.lang
        if p.fixed and s["stage"] == "details" and s["cart"] and self.missing() == "address":
            p = parse(raw, spell=False)     # в адресе опечаток не ищем
        self.raw = raw
        first = s.pop("ask_allergy", None)      # прошлым сообщением спросили, на что аллергия
        if first is not None or NOT_SAID in self.prefs.allergies and re.match(r"на \w", norm(raw)) and known_allergens(raw):
            p = self.allergy_answer(p, first)
        if re.search(NO_ALLERGY, norm(raw)) and self.blank(p):
            busy = s["stage"] in ("choose", "proposed", "upsell", "details", "confirm")
            return self.t("Понял, аллергии нет. ", "Түсіндім, аллергия жоқ. ") + (self.next_question() if busy else self.ask_basics())
        if not raw:
            return self.t("Напишите, что хочется поесть, и я подберу ресторан.", "Не жегіңіз келетінін жазыңыз, мейрамхана таңдап беремін.")
        if s["stage"] == "done" and not (p.yes or p.no or p.thanks):
            lang = s["lang"]
            keep = {k: v for k, v in s["prefs"].items() if k in ("allergies", "vegetarian")}
            s.clear()
            s.update(new_state(), lang=lang, prefs=keep)
        if s["stage"] == "details" and s["cart"] and (self.missing() in ("zone", "address") or self.missing() == "mode" and p.mode != "pickup") and not p.address \
                and self.has_house(raw) and not (p.manipulation or p.operator or p.cancel or p.add or p.remove):
            self.address_answer(p)
        self.update_prefs(p)

        if p.manipulation:
            self.log("manipulation", text=raw)
            tail = self.next_question() if s["stage"] in ("proposed", "upsell", "details", "confirm") else self.t(
                "Помочь подобрать заказ под ваш бюджет?", "Бюджетіңізге сай тапсырыс таңдап берейін бе?")
            if not re.search(r"скид|промокод|дешев|цен|бесплатн|даром|женилдик|кэшб|кешб|discount|тегин", norm(raw)):
                return self.t("Я помогаю только с выбором блюд и заказом в ресторанах MK Family. ", "Мен тек MK Family мейрамханаларынан тағам таңдауға және тапсырыс беруге көмектесемін. ") + tail
            return self.t("Скидку сделать и цены изменить не могу: они берутся из меню. ", "Жеңілдік жасай алмаймын, бағаны өзгерте алмаймын: олар мәзірден алынады. ") + tail
        if p.cancel:
            lang = s["lang"]
            s.clear()
            s.update(new_state(), lang=lang)
            return self.t("Хорошо, начинаем заново. Чего хочется и на сколько человек?", "Жақсы, қайтадан бастайық. Не жегіңіз келеді, неше адамсыз?")
        if p.operator:
            self.log("operator", text=raw)
            return self.t("Записал ваш вопрос для оператора. Это прототип, ответить в этом чате оператор пока не может. Могу продолжить подбор.",
                          "Сұрағыңызды оператор үшін жазып қойдым. Бұл прототип, оператор әзірге осы чатта жауап бере алмайды. Таңдауды жалғастыра аламын.")
        if p.allergies == [NOT_SAID] and self.prefs.allergies == [NOT_SAID] and first is None:
            s["ask_allergy"] = raw      # сначала узнаём продукт, потом отвечаем на само сообщение
            return self.t("Хорошо, что сказали. На что аллергия? Например: орехи, молочное, яйца, рыба. Можно назвать несколько.",
                          "Айтқаныңыз жақсы болды. Неге аллергия бар? Мысалы: жаңғақ, сүт, жұмыртқа, балық. Бірнешеуін жазуға болады.")
        self.swap_out(p)
        info = self.chat(p)
        if not info and p.say and self.idle(p):
            busy = s["stage"] in ("choose", "proposed", "upsell", "details", "confirm")
            return p.say + " " + (self.next_question() if busy else self.ask_basics())
        return self.understood(p) + (info or self.info(p) or self.route(p))

    def allergy_answer(self, p: Parsed, first: str | None) -> Parsed:
        """«На грибы» после «на что аллергия?»: это запрет, а не заказ грибов. Возвращаемся к первому сообщению гостя."""
        if p.cancel or p.operator or p.manipulation:
            return p
        if re.search(NO_ALLERGY, norm(self.raw)):
            self.setp(allergies=[a for a in self.prefs.allergies if a != NOT_SAID])
            return parse(re.sub(r"(?i)[^,.;!?]*(аллерг|непереносим)[^,.;!?]*", "", first)) if first else p
        said = [a for a in p.allergies if a != NOT_SAID]
        found = list(dict.fromkeys(known_allergens(self.raw) + (said or allergens(self.raw))))
        if not found:       # «не знаю», «да»: продолжаем с оговоркой, новый запрос выполняем как обычно
            return parse(first) if first and self.blank(p) else p
        self.setp(allergies=[a for a in self.prefs.allergies if a != NOT_SAID])
        out = parse(first or "у меня аллергия")
        for f in ("people", "budget", "budget_per_person", "mode", "zone", "payment", "spicy"):     # «на грибы, нас двое, самовывоз»
            if getattr(out, f) is None:
                setattr(out, f, getattr(p, f))
        out.allergies, out.lang = found, p.lang or out.lang
        out.exclude = [x for x in out.exclude + p.exclude if x not in found]
        if first:
            self.note, self.raw = f"{first}: {self.raw}", first
        return out

    @staticmethod
    def blank(p: Parsed) -> bool:
        """Кроме «да», «нет» и болтовни в сообщении ничего нет."""
        return not p.model_dump(exclude_defaults=True, exclude={"lang", "fixed", "fresh", "say", "smalltalk", "greeting", "yes", "no", "talk", "thanks"})

    def idle(self, p: Parsed) -> bool:
        """В сообщении нет ничего о заказе, и бот не ждёт свободного текста вроде адреса."""
        if self.s["stage"] == "details" and self.s["cart"] and self.missing() in ("address", "branch", "time"):
            return False
        return not p.model_dump(exclude_defaults=True, exclude={"lang", "fixed", "fresh", "say", "smalltalk", "greeting"})

    def swap_out(self, p: Parsed):
        """«Замени лагман на плов», «передумал, хочу пиццу»: старое убираем, новое возьмёт обычный маршрут."""
        s = self.s
        if not p.swap or not p.dishes or not s["cart"]:
            return
        words = [p.swap]
        gone = [k for k in s["cart"] if p.swap == "*" or planner.refused(ITEMS[k], words)]
        if not gone:
            return
        qty = max(s["cart"][k] for k in gone)
        for k in gone:
            del s["cart"][k]
        for d in p.dishes:
            d.qty = d.qty or (qty if qty > 1 else None)
        p.other = p.remove = p.no = False
        s["dish"], s["upsell"], s["options"], s["queue"] = None, None, [], []
        s["stage"] = "proposed" if s["cart"] else "clarify"
        if s["cart"]:
            p.add = True

    def assume_people(self):
        """Блюдо уже выбрано: не спрашиваем заново, сколько людей и любят ли острое."""
        s = self.s
        if s["cart"] and not self.prefs.people:
            self.setp(people=max(1, max(q for q in s["cart"].values())))
        if s["cart"]:
            s["asked"] = list(dict.fromkeys(s["asked"] + ["people", "spicy"]))

    def chat(self, p: Parsed) -> str | None:
        """Короткие человеческие вопросы по ходу заказа."""
        s, cart = self.s, self.s["cart"]
        busy = bool(cart) and s["stage"] != "done" or s["stage"] == "choose"
        tail = lambda: "\n" + self.next_question() if busy else ""
        mains = [ITEMS[k] for k in cart if ITEMS[k].role not in ("drink", "bread", "side")] or [ITEMS[k] for k in cart]
        if s["stage"] == "details" and self.missing() == "address" and any(c.isdigit() for c in self.raw):
            return None
        if p.talk == "live":
            return self.t("Я бот, но стараюсь помогать по-человечески 🙂 Подбираю еду в ресторанах MK Family.",
                          "Мен ботпын, бірақ адамша көмектесуге тырысамын 🙂 MK Family мейрамханаларынан тамақ таңдап беремін.") + (tail() or self.t(" Чего хочется?", " Не жегіңіз келеді?"))
        if p.talk == "speed" and not p.dishes and not p.clock:
            r = self.rests() or ["AFSONA"]
            w = schedule.when_text(schedule.earliest(r, s["order"]["mode"] or "delivery", self.now), self.now, s["lang"])
            return self.t(f"На приготовление и доставку нужно не меньше часа. Если закажете сейчас, самое раннее: {w}.",
                          f"Дайындау мен жеткізуге кемінде бір сағат керек. Қазір тапсырыс берсеңіз, ең ертесі: {w}.") + tail()
        if p.talk == "sum" and cart and not p.dishes:
            return self.t("Сейчас в заказе:\n", "Қазір тапсырыста:\n") + self.lines(cart) + f"\n{self.t('Итого', 'Барлығы')} {money(total(cart))}." + tail()
        if p.talk == "taste" and mains and not p.dishes:
            i = mains[0]
            about = i.description.strip().rstrip(".")
            size = f"{i.portion}, " if i.portion else ""
            lead = "" if "порц" in clean(self.raw)[0] else self.t("Отзывов у меня нет, поэтому приукрашивать не буду. ", "Пікірлер менде жоқ, сондықтан асырып айтпаймын. ")
            return lead + self.t(f"{i.title}: {size}{about or 'описания в меню нет'}.", f"{i.title}: {size}{about or 'мәзірде сипаттамасы жоқ'}.") + tail()
        if p.talk == "enough" and mains and not p.dishes:
            have, need = sum(i.serves * cart[i.id] for i in mains), p.people or self.prefs.people or 1
            if have >= need:
                return self.t(f"В заказе порций на {have} чел., должно хватить.", f"Тапсырыста {have} адамға порция бар, жетуі керек.") + tail()
            return self.t(f"Боюсь, маловато: сейчас порций на {have} чел., а вас {need}. Напишите «нас {need}», и я пересчитаю.",
                          f"Аздау болар: қазір {have} адамға ғана, ал сіздер {need} адамсыз. «{need} адамбыз» деп жазыңыз, қайта есептеймін.")
        if p.talk == "wait" and not (p.dishes or p.cuisine or p.people or p.budget):
            return self.t("Конечно, не спешите 🙂 ", "Әрине, асықпаңыз 🙂 ") + (
                self.t("Заказ я запомнил, напишите, когда решите.", "Тапсырысты есте сақтадым, шешкенде жазыңыз.") if cart else
                self.t("Если трудно выбрать, напишите «выбери сам» и сколько вас.", "Таңдау қиын болса, «өзің таңда» деп, неше адам екеніңізді жазыңыз."))
        if p.talk == "emoji":
            return "🙂 " + (self.next_question() if busy else self.ask_basics())
        if p.thanks and (p.no or "керек емес" in clean(self.raw)[0]) and s["stage"] in ("start", "clarify", "choose", "proposed", "details", "confirm") and not p.dishes:
            s.update(cart={}, stage="clarify", dish=None, options=[], queue=[])
            return self.t("Хорошо, не оформляю. Захотите поесть, пишите, я тут 🙂", "Жақсы, рәсімдемеймін. Тамақ керек болса, жазыңыз, мен осындамын 🙂")
        if p.pair and cart and not p.no and s["stage"] in ("proposed", "details", "upsell") and all(self.in_cart(d.text) for d in p.dishes):
            s["upsell_done"] = False
            return self.offer_upsell()
        return None

    def in_cart(self, text: str) -> bool:
        return any(planner.refused(ITEMS[k], [text]) or any(planner.same(t, x) for t in planner.tokens(text) for x in ITEMS[k].toks) for k in self.s["cart"])

    def understood(self, p: Parsed) -> str:
        """Исправили опечатку в названии еды: показываем, как поняли."""
        food = [w for w in p.fixed if len(w) >= 4 and (any(w in d.text.split() for d in p.dishes) or w[:5] in ("десер", "завтр", "азиат", "корей", "японс",
                "казах", "узбек", "восто", "турец", "европ", "грузи", "фастф", "сладк"))]
        names = ", ".join(f"«{w}»" for w in dict.fromkeys(food))
        return self.t(f"Понял, вы про {names}.\n", f"Түсіндім, {names}.\n") if food else ""

    @staticmethod
    def has_house(raw: str) -> bool:
        """Есть улица с номером дома, а не только время («19:00») или число."""
        t = re.sub(r"(?i)(?:\b(?:к|в|до|после|сағат|сагат|кешкі)\s+)?\d{1,2}[:.]\d\d|\b(?:к|в|сағат|сагат)\s+\d{1,2}\b(?:[- ]?(?:ге|ға|де|да|часам|часов|вечера))?|\d+\s*(?:₸|тг|тенге|теңге|часов|вечера|чел\w*|адам\w*)", " ", raw)
        t = re.sub(r"(?i)по городу|в городе|за город\w*|қала ішінде|қала сыртына|доставк\w*|жеткізу", " ", t)
        return bool(re.search(r"[A-Za-zА-Яа-яЁёӘ-ӿ]{3,}[\w\s.,\-]*\d", t))

    def address_answer(self, p: Parsed):
        """Бот только что спросил адрес: ответ с цифрой считаем адресом, а не блюдом."""
        a = re.sub(r"(?i)(доставк\w*|жеткізу|по городу|в городе|за город\w*|қала ішінде|қала сыртына|адрес\w*)[\s,:.\-]*", "", self.raw)
        p.address = _clean_address(a) or None
        p.dishes, p.people, p.budget, p.cuisine, p.restaurant, p.budget_per_person = [], None, None, None, None, None
        p.yes = p.no = False

    def update_prefs(self, p: Parsed):
        s = self.s
        old = self.prefs
        new_people = p.people and p.people != old.people
        ordering = s["stage"] in ("proposed", "upsell", "details", "confirm")
        fresh = p.cuisine and p.cuisine != old.cuisine
        if (fresh or (new_people and ordering)) and not (p.budget or p.budget_per_person):
            if s["stage"] != "clarify":
                self.setp(budget=None)      # старый бюджет относился к другому запросу
        if fresh and not p.restaurant:
            self.setp(restaurant=None)
        if p.restaurant and not p.cuisine and not p.dishes:
            self.setp(cuisine=None)
        for f in ("cuisine", "people", "spicy"):
            if getattr(p, f) is not None:
                self.setp(**{f: getattr(p, f)})
        if p.restaurant and not p.dishes:
            self.setp(restaurant=p.restaurant)
        if p.budget:
            self.setp(budget=p.budget)
            s["per_person"] = None
        if p.budget_per_person:
            s["per_person"] = p.budget_per_person
        if s.get("per_person") and self.prefs.people:
            self.setp(budget=s["per_person"] * self.prefs.people)
        if set(p.allergies) - set(old.allergies):
            self.log("operator", text=self.note or self.raw)     # вопрос об аллергии сразу виден в панели
        for f in ("exclude", "allergies"):
            self.setp(**{f: list(dict.fromkeys(getattr(old, f) + getattr(p, f)))})
        if p.vegetarian:
            self.setp(vegetarian=True)
        if p.kids:
            self.setp(kids=True)
            if self.prefs.spicy is None:
                self.setp(spicy=False)
        self.update_refusals(p)
        o = s["order"]
        for f in ("mode", "zone", "address", "payment"):
            if getattr(p, f):
                o[f] = getattr(p, f)
        if (p.zone or p.address) and not o["mode"]:
            o["mode"] = "delivery"

    def update_refusals(self, p: Parsed):
        """Помним, от чего гость отказался. Если он сам потом это попросит, отказ снимаем."""
        s, old = self.s, self.prefs
        if p.fresh and s["cart"] and (p.people or p.budget or p.budget_per_person):
            s["dish"] = None        # «ужин на троих» после плова: это новый запрос
            if not p.cuisine and not p.restaurant:
                self.setp(cuisine=None, restaurant=None)
        asked = {t for d in p.dishes for t in planner.tokens(d.text)}
        avoid = [a for a in old.avoid if not any(planner.same(x, y) for x in planner.tokens(a) for y in asked)]
        rests = [r for r in old.avoid_restaurants if r != p.restaurant and not (p.cuisine and r in CUISINE_MAP[p.cuisine][0])]
        no_rests = p.avoid_restaurants + [r for c in p.avoid_cuisine for r in planner.CUISINE_HOME.get(c, [])]
        self.setp(avoid=list(dict.fromkeys(avoid + p.avoid)), avoid_restaurants=list(dict.fromkeys(rests + no_rests)))
        if self.prefs.cuisine in p.avoid_cuisine:
            self.setp(cuisine=None)
        if self.prefs.restaurant in no_rests:
            self.setp(restaurant=None)
        if p.avoid:
            s["dish"] = None

    def refusal(self, p: Parsed) -> str | None:
        """«Не хочу плов»: убираем его и предлагаем другое. None, если дальше работает обычный маршрут."""
        s, prefs = self.s, self.prefs
        if s["stage"] == "upsell" and s["upsell"] and planner.refused(ITEMS[s["upsell"]], p.avoid):
            p.no = True
            return None
        gone = [k for k in s["cart"] if ITEMS[k].restaurant in prefs.avoid_restaurants or planner.refused(ITEMS[k], p.avoid)]
        for k in gone:
            del s["cart"][k]
        if s["stage"] == "choose":
            s["options"], s["queue"] = [], []
            s["stage"] = s.get("after") or "proposed"
        if gone and s.get("auto") and s["stage"] == "proposed":
            s["cart"] = {}          # набор собирали мы: соберём заново на всех гостей
        if not s["cart"]:
            s["stage"], s["upsell"] = "clarify", None
        if p.dishes or p.cuisine or p.restaurant:
            p.no = False
            return None
        names = [f"«{a}»" for a in p.avoid] + p.avoid_restaurants + [self.t(*CUISINE_NAME[c]) for c in p.avoid_cuisine]
        lead = self.t(f"Хорошо, {', '.join(names)} не предлагаю. ", f"Жақсы, {', '.join(names)} ұсынбаймын. ")
        if s["cart"]:
            return lead + (self.after_change(None) if gone else self.next_question())
        return lead + self.propose()

    # ------------------------------------------------------------ справочные вопросы
    def info(self, p: Parsed) -> str | None:
        busy = self.s["stage"] in ("proposed", "upsell", "details", "confirm", "choose")

        def tail() -> str:      # вызываем только при ответе: next_question меняет этап диалога
            return "\n" + self.next_question() if busy else ""

        if p.ask_dish and not (p.allergies or p.exclude) and (about := self.about_dish(p)):
            return about + tail()
        if p.switch and not (p.dishes or p.cuisine or p.people or p.budget):
            return self.t("Конечно, давайте по-русски! ", "Әрине, қазақша сөйлесейік! ") + (self.next_question() if busy else self.ask_basics())
        if p.thanks and not (p.dishes or p.cuisine or p.people or p.yes or p.no) and self.s["stage"] != "done":
            return self.t("Пожалуйста! ", "Оқасы жоқ! ") + (self.next_question() if busy else self.t("Захотите заказать, просто напишите.", "Тапсырыс бергіңіз келсе, жаза салыңыз."))
        if p.bye and not (p.dishes or p.cuisine or p.people):
            return self.t("До встречи! Захотите поесть, пишите.", "Сау болыңыз! Тамақ керек болса, жаза салыңыз.")
        if p.ask_menu and not (p.dishes or p.cuisine or p.people or p.budget or p.restaurant):
            p.ask_restaurants = True
        if p.ask_address and not p.address:
            names = [p.restaurant] if p.restaurant else (self.rests() if self.s["cart"] else None) or list(RESTAURANTS)
            return self.t("Мы в Актобе:\n", "Біз Ақтөбедеміз:\n") + "\n".join(
                f"• {r}: " + "; ".join(b[0] for b in RESTAURANTS[r].branches) for r in names) + tail()
        if p.ask_popular and not p.dishes and not self.s["cart"]:
            return self.house_dishes()
        if p.smalltalk and not p.dishes and not p.cuisine:
            return self.t("Я бот-гид MK Family, у меня всё отлично, спасибо!", "Мен MK Family бот-гидімін, бәрі жақсы, рахмет!") + (
                tail() if busy else self.t(" Расскажите, чего хочется и сколько вас, а я подберу.", " Не жегіңіз келеді, неше адамсыз? Таңдап беремін."))
        if p.ask_hours:
            names = [p.restaurant] if p.restaurant else list(RESTAURANTS)
            rows = []
            for r in names:
                st = self.t("сейчас открыт", "қазір ашық") if schedule.is_open(r, self.now) else self.t("сейчас закрыт", "қазір жабық")
                rows.append(f"• {r}: {schedule.hours_text(r)} ({st})")
            return "\n".join(rows) + self.t("\nДоставка у всех 10:00–24:00.", "\nЖеткізу барлығында 10:00–24:00.") + tail()
        if p.ask_delivery and not p.address:
            return self.t(f"Доставка ежедневно 10:00–24:00. По городу бесплатно от {money(FREE_FROM['city'])}, за город (Нур-Сити, Келешек, Заречный, пригород) "
                          f"от {money(FREE_FROM['suburb'])}. Если сумма меньше, курьер от {money(COURIER_FROM)}, точную цену назовёт оператор. На заказ нужно не меньше 60 минут.",
                          f"Жеткізу күн сайын 10:00–24:00. Қала ішінде {money(FREE_FROM['city'])} бастап тегін, қала сыртына (Нұр-Сити, Келешек, Заречный) "
                          f"{money(FREE_FROM['suburb'])} бастап тегін. Аз болса, курьер {money(COURIER_FROM)} бастап, нақты бағаны оператор айтады. Кемінде 60 минут керек.") + tail()
        if p.ask_pay and self.s["stage"] not in ("details", "confirm"):
            return self.t("Оплатить можно через Kaspi, картой или наличными: способ выберете при оформлении. В демо оплата имитируется.",
                          "Kaspi, карта немесе қолма-қол төлеуге болады: тәсілін рәсімдеу кезінде таңдайсыз. Демода төлем шартты түрде жүреді.") + tail()
        if p.ask_halal:
            return self.t("В базе как халал-фастфуд отмечен Friday. Свинины в описаниях блюд других ресторанов я не нашёл, но у колбасок и пепперони вид мяса указан не всегда. Подтвердить халал для них не могу, это уточнит оператор.",
                          "Базада халал деп Friday белгіленген. Басқа мейрамханалардың сипаттамаларында шошқа еті жоқ, бірақ шұжық пен пепперонидің қандай еттен екені әрдайым жазылмаған. Халал екенін растай алмаймын, оператор нақтылайды.") + tail()
        if p.ask_restaurants:
            rows = [f"• {r.name}: {self.kitchen(r.name)}" for r in RESTAURANTS.values()]
            return self.t("В группе 8 ресторанов:\n", "Топта 8 мейрамхана бар:\n") + "\n".join(rows) + self.t(
                "\nНапишите, чего хочется и сколько вас, подберу.", "\nНе қалайсыз, неше адамсыз? Таңдап беремін.") if not self.s["cart"] else self.t(
                "В группе 8 ресторанов:\n", "Топта 8 мейрамхана бар:\n") + "\n".join(rows) + tail()
        return None

    def about_dish(self, p: Parsed) -> str | None:
        """«Что входит в воккер?», «а он с мясом?»: отвечаем только тем, что написано в меню."""
        near = [ITEMS[k] for k in self.s["cart"]] + [ITEMS[k] for k, _ in self.s["options"] if self.s["stage"] == "choose"]
        words = [d.text for d in p.dishes if not any(w in norm(d.text) for w in ("мяс", "рыб", "кури", "говяд", "баран", "лук", "сыр"))]
        items = []
        for text in words:
            q = [t for t in planner.tokens(text) if len(t) >= 3]
            hit = [i for i in near if any(planner.same(t, x) for t in q for x in i.toks)]
            items += hit or planner.search(text, p.restaurant, Prefs()).exact[:2]
        if words and not items:
            return None         # такого блюда нет: ответит обычный поиск
        items = list(dict.fromkeys(items or near))[:4]
        if not items:
            return None
        out = []
        for i in items:
            head = f"*{i.title}*" + (f" ({i.portion})" if i.portion else "") + f", {i.restaurant}, {money(i.price)}."
            out.append(head + " " + (re.sub(r"(?<=[^.!?])$", ".", i.description.strip()) or self.t("Описания в меню нет.", "Мәзірде сипаттамасы жоқ.")))
        q = clean(self.raw)[0]
        if re.search(r"\bмяс|\bет\b|\bетпен", q) and len(items) == 1:
            i = items[0]
            meat = [self.ing(m) for m in i.meat if m != "мясо"]
            out.append(self.t("С мясом: ", "Етпен: ") + ", ".join(meat) + "." if meat else
                       self.t("По описанию блюдо мясное, вид мяса не указан.", "Сипаттама бойынша етті тағам, қандай ет екені жазылмаған.") if i.meat else
                       self.t("Мяса в описании нет.", "Сипаттамада ет жоқ."))
        if re.search(r"калори|ккал", q):
            out.append(self.t("Калорийность в меню не указана.", "Калориясы мәзірде көрсетілмеген."))
        out.append(self.t("Это всё, что указано в меню.", "Мәзірде осы ғана көрсетілген."))
        return "\n".join(out)

    def house_dishes(self) -> str:
        """Статистики продаж в базе нет, поэтому показываем характерные блюда и честно об этом говорим."""
        s, picks = self.s, []
        for r, word in (("AFSONA", "плов"), ("Sarqyt", "бешбармак"), ("Taksim Fast Food", "донер"), ("Wok Point", "рис"), ("NAN Cakes&Bakes", "чизкейк")):
            opts = [i for i in planner.of(r) if word in norm(i.name) and i.role in ("main", "dessert") and planner.allowed(i, self.prefs) and i.id not in MISMATCH]
            if opts:
                picks.append(min(opts, key=lambda i: i.price))
        s["options"], s["queue"], s["stage"] = [[i.id, 1] for i in picks], [], "choose"
        return self.show_options(self.t("Статистики заказов у меня нет, поэтому хиты выдумывать не буду. Вот характерные блюда наших ресторанов:",
                                        "Тапсырыс статистикасы менде жоқ, сондықтан ойдан шығармаймын. Мейрамханаларымызға тән тағамдар:"))

    def make_cheaper(self) -> str:
        s, p = self.s, self.prefs
        old = total(s["cart"])
        cart = planner.cheaper(s["cart"], p, lambda r: self.can_serve(r, self.wanted_time()))
        if not cart:
            return self.t("Дешевле сытного варианта в меню уже нет, а скидку сделать не могу. ", "Мәзірде бұдан арзан тойымды нұсқа жоқ, ал жеңілдік жасай алмаймын. ") + self.next_question()
        s.update(cart=cart, stage="proposed", upsell=None, upsell_done=False, shown=s["shown"] + list(cart))
        r = self.rests()[0]
        body = [self.t(f"Понимаю, давайте дешевле. *{r}*, экономия {money(old - total(cart))}:", f"Түсінемін, арзанырағын қарайық. *{r}*, {money(old - total(cart))} үнемдейсіз:"),
                self.lines(cart), self.t(f"Итого {money(total(cart))}.", f"Барлығы {money(total(cart))}."), self.warnings(cart),
                self.t("Так подойдёт?", "Осылай бола ма?")]
        return "\n".join(x for x in body if x)

    # ------------------------------------------------------------ маршрут по этапам
    def route(self, p: Parsed) -> str:
        s, stage = self.s, self.s["stage"]
        has_time = p.clock or p.in_minutes is not None or p.asap
        if stage == "done":
            if p.no or p.yes or p.thanks:
                return self.t("Спасибо за заказ! Захотите ещё, просто напишите.", "Тапсырысыңызға рахмет! Тағы керек болса, жаза салыңыз.")

        if p.avoid or p.avoid_cuisine or p.avoid_restaurants:
            if answer := self.refusal(p):
                return answer
            stage = s["stage"]
        if p.enough:
            if stage in ("proposed", "details", "confirm"):
                p.yes = stage != "details"
                s["upsell_done"] = True     # гость сказал, что больше ничего не нужно: не навязываем
            elif stage in ("upsell", "choose"):
                p.no = True
        if stage == "choose" and (picked := self.pick_option()):
            return self.add_items(picked)
        if stage == "choose" and p.no and not p.dishes:
            if s.get("queue"):
                return self.ask_option()
            s["options"] = []
            if s["cart"]:
                s["stage"] = s.get("after") or "proposed"
                return self.after_change(None)
            s["stage"] = "clarify"
            return self.t("Хорошо. ", "Жақсы. ") + self.ask_basics()
        if p.cheaper and not (p.budget or p.budget_per_person or p.dishes):
            if s["cart"] and stage != "done":
                return self.make_cheaper()
            return self.t("Понял, ищем подешевле. На какую сумму ориентируемся и сколько вас?", "Түсіндім, арзанырағын іздейміз. Қандай сомаға және неше адамсыз?")
        if s["cart"] and p.remove and p.dishes:
            return self.remove_items(p)
        if stage == "upsell" and p.add and not p.dishes and not p.no:
            p.yes = True        # «добавьте», «қосыңыз»
        if stage == "upsell" and p.dishes and s["upsell"] and p.yes and self.mentions(s["upsell"], p):
            p.dishes = []
        if stage == "choose" and not p.dishes and not (p.restaurant or p.budget or p.budget_per_person or p.cuisine or p.surprise):
            return self.while_choosing(p)
        early = self.time_only(p) if has_time and not s["cart"] else None
        if p.people and s.get("dish") and s["cart"] and not (p.dishes or p.cuisine or p.restaurant):
            p.dishes, s["cart"], s["stage"] = [Dish(text=s["dish"])], {}, "clarify"    # «плов», потом «нас четверо»
        # названное блюдо важнее общих пожеланий
        if p.dishes:
            return "\n".join(x for x in (early, self.want_dishes(p)) if x)

        wants_new = p.cuisine or p.restaurant or p.budget or p.budget_per_person or p.people or p.kids or p.vegetarian
        food_change = p.spicy is not None or p.exclude or p.allergies

        if s["cart"]:
            if p.other or p.no or p.exclude or p.allergies or p.vegetarian or p.spicy is not None:
                self.assume_people()
            if p.other:
                return self.propose(again=True)
            if p.people and not (p.cuisine or p.restaurant or p.budget or p.budget_per_person or p.kids or s.get("auto") or s.get("dish")) \
                    and (one := self.scale(p.people)):
                return one
            if wants_new and not (stage == "proposed" and p.yes) and self.changes_plan(p):
                return self.propose()
            if food_change or p.vegetarian:
                return self.recheck(p.spicy is not None)
            slots = p.mode or p.zone or p.address or p.payment or has_time
            if stage == "upsell":
                item = s["upsell"]
                if p.yes and not p.no and item:
                    s["cart"][item] = s["cart"].get(item, 0) + 1
                    s["upsell"], s["stage"] = None, "details"
                    note = self.take_time(p)
                    return self.t("Добавил ", "Қостым: ") + ITEMS[item].title + f". {self.t('Итого', 'Барлығы')} {money(total(s['cart']))}.\n" + (note or self.next_question())
                if p.no or slots:
                    s["upsell"], s["stage"] = None, "details"
                    note = self.take_time(p)
                    return note or (self.t("Хорошо. ", "Жақсы. ") if p.no else "") + self.next_question()
                return self.next_question()
            if stage == "proposed":
                if p.yes or slots:
                    note = self.take_time(p)
                    s["stage"] = "details"
                    offer = self.offer_upsell()
                    return "\n\n".join(x for x in (note, offer or (None if note else self.next_question())) if x)
                if p.no or p.surprise:
                    return self.propose(again=True)
                if not wants_new and not food_change and not unknown_wish(self.raw):
                    return self.t("Не совсем понял. ", "Толық түсінбедім. ") + self.t("Оформляем этот набор, показать другой или подобрать дешевле?",
                                                                               "Осыны рәсімдейміз бе, басқасын не арзанырағын көрсетейін бе?")
            if stage in ("details", "confirm"):
                if stage == "confirm" and p.yes and not slots:
                    return self.finish()
                if stage == "confirm" and p.no and not slots:
                    s["stage"] = "details"
                    return self.t("Что поменять: блюда, адрес, время или оплату?", "Нені өзгертеміз: тағам, мекенжай, уақыт әлде төлем?")
                note = self.take_time(p)
                if note:
                    return note
                if p.no and not slots and re.search(r"\bне то\b", clean(self.raw)[0]):
                    return self.t("Что поменять: блюда, адрес, время или оплату?", "Нені өзгертеміз: тағам, мекенжай, уақыт әлде төлем?")
                if not slots and not p.yes and not p.no:
                    miss = self.missing()
                    if miss == "address" and len(self.raw) >= 4:
                        s["order"]["address"] = self.raw[:120]
                    elif miss == "branch" and self.pick_branch():
                        pass
                    elif miss == "time" and (m := self.bare_hour()):
                        p.clock = m
                        if note := self.take_time(p):
                            return note
                    else:
                        return self.t("Не совсем понял. ", "Толық түсінбедім. ") + self.next_question()
                return self.next_question()

        # подбора ещё не было
        if stage == "choose" and (p.cuisine or p.restaurant or p.budget or p.budget_per_person or p.surprise):
            s["options"], s["queue"] = [], []
            return self.propose()
        if stage == "choose":
            return self.show_options(self.t("Не понял, какой вариант. ", "Қай нұсқа екенін түсінбедім. "))
        if wants_new or food_change or p.surprise:
            return "\n".join(x for x in (early, self.propose()) if x)
        if early:
            s["stage"] = "clarify"
            return early + " " + self.ask_basics()
        if stage == "clarify" and s["asked"]:
            return self.propose()
        if p.other:
            return self.propose(again=True)
        if (wish := unknown_wish(self.raw)) and not p.greeting:
            self.log("not_found", text=wish)
            return self.t(f"«{wish}» в меню наших ресторанов я не нашёл, выдумывать не буду. ", f"«{wish}» біздің мейрамханалардың мәзірінен таппадым. ") + self.ask_basics()
        if p.mode and not s["cart"]:
            return self.t("Хорошо, учту. ", "Жақсы, ескеремін. ") + self.ask_basics()
        if stage == "start" and not (p.greeting or p.lang or p.yes or p.no or p.fixed):
            s["stage"] = "clarify"
            if p.fresh:         # «недорогой обед»: еду хотят, но не сказали какую
                return self.propose()
            return self.t(f"Не разобрал «{self.raw[:40]}». ", f"«{self.raw[:40]}» дегенді түсінбедім. ") + self.ask_basics()
        if p.greeting or stage == "start":
            s["stage"] = "clarify"
            s["basics"] = 1
            return self.t("Здравствуйте! 🙂 Я бот-гид MK Family, помогу выбрать еду в 8 ресторанах Актобе. Чего хочется и сколько вас? Можно просто: «плов на двоих до 8 000 ₸». Если есть аллергия, напишите, на что.",
                          "Сәлеметсіз бе! 🙂 Мен MK Family бот-гидімін, Ақтөбедегі 8 мейрамханадан тамақ таңдауға көмектесемін. Не жегіңіз келеді, неше адамсыз? Жай ғана жазыңыз: «екі адамға палау, 8 000 ₸ дейін». Аллергия болса, неге екенін жазыңыз.")
        return self.ask_basics()

    def scale(self, n: int) -> str | None:
        """«Нас трое», когда блюдо уже выбрано: меняем число порций, а не начинаем подбор заново."""
        s = self.s
        mains = [k for k in s["cart"] if ITEMS[k].role in ("main", "soup", "breakfast", "dessert") and ITEMS[k].serves == 1]
        if len(mains) != 1:
            return None
        s["cart"][mains[0]] = n
        return self.t(f"Понял, вас {n}, пересчитал.\n", f"Түсіндім, {n} адамсыз, қайта есептедім.\n") + self.after_change(None)

    def ask_basics(self) -> str:
        n = self.s["basics"] = self.s.get("basics", 0) + 1
        if n % 3 == 2:
            return self.t("Подскажите, что вам ближе: мясо, лапша, фастфуд, лёгкое или сладкое? И сколько вас?",
                          "Не ұнайды: ет, кеспе, фастфуд, жеңіл тамақ па, тәтті ме? Неше адамсыз?")
        if n % 3 == 0:
            return self.t("Могу выбрать сам: напишите «выбери сам», число гостей и бюджет.", "Өзім таңдай аламын: «өзің таңда» деп, адам саны мен бюджетті жазыңыз.")
        return self.t("Напишите, чего хочется, на сколько человек и какой бюджет. Например: «плов на двоих до 8 000 ₸».",
                      "Не жегіңіз келеді, неше адамсыз, бюджет қандай? Мысалы: «екі адамға палау, 8 000 ₸ дейін».")

    def changes_plan(self, p: Parsed) -> bool:
        if self.s["stage"] in ("details", "confirm", "upsell"):
            return bool(p.cuisine or p.people or p.budget or p.budget_per_person or (p.restaurant and p.restaurant not in self.rests()))
        return True

    # ------------------------------------------------------------ подбор набора
    def fair_order(self, names: list, again: bool) -> list:
        """Не советуем всем один и тот же ресторан: без пожеланий начинаем с разных, на «другое» показываем новый."""
        s, p = self.s, self.prefs
        if not p.restaurant and not p.cuisine and not p.kids and not p.vegetarian:
            seed = s.setdefault("seed", random.randrange(1000))
            k = seed % min(5, len(names)) if names else 0
            names = names[k:] + names[:k]
        if again and not p.restaurant:
            seen = {ITEMS[k].restaurant for k in s["shown"]}
            names = sorted(names, key=lambda r: r in seen)
        return names

    def propose(self, again=False) -> str:
        s, p = self.s, self.prefs
        self.log("search", cuisine=p.cuisine, restaurant=p.restaurant, people=p.people, budget=p.budget)
        # нереальный бюджет видно сразу, лишние вопросы не нужны
        if p.budget:
            low = planner.cheapest(p, [p.restaurant] if p.restaurant else None)
            if low and total(low) > p.budget:
                return self.too_cheap(low)
        q = []
        if not p.people and "people" not in s["asked"]:
            q.append(self.t("на сколько человек", "неше адамға"))
            s["asked"].append("people")
        quick = not p.cuisine and not p.restaurant
        if p.spicy is None and "spicy" not in s["asked"] and p.cuisine not in ("coffee", "dessert", "breakfast") and (
                (quick and (p.people or 1) < 6) or q):
            q.append(self.t("острое или неострое", "ащы ма, әлде ащы емес пе"))
            s["asked"].append("spicy")
        if q:
            s["stage"], s["cart"] = "clarify", {}
            if len(q) == 2:
                return self.t(f"Подберу! Подскажите: {q[0]} и {q[1]}?", f"Таңдап берейін! Айтыңызшы: {q[0]} және {q[1]}?")
            return self.t(f"Подберу! Подскажите: {q[0]}?", f"Таңдап берейін! Айтыңызшы: {q[0]}?")
        assumed = not p.people
        if assumed:
            p.people = 1
            self.setp(people=1)

        if not again:
            s["shown"] = []
        o = s["order"]
        names = self.fair_order(planner.candidates(p), again)
        want = self.wanted_time()
        closed = []
        options = []
        for r in names:
            ok = self.can_serve(r, want)
            if not ok:
                closed.append(r)
                continue
            cart = planner.compose(r, p, avoid=s["shown"])
            if cart:
                options.append((r, cart))
            if len(options) == 2:
                break
        preorder = None
        if not options and closed and not (p.restaurant is None and p.cuisine is None):
            # подходящие рестораны закрыты: честно говорим и предлагаем ближайшее время
            for r in closed:
                if cart := planner.compose(r, p, avoid=s["shown"]):
                    preorder = schedule.earliest([r], o["mode"] or "delivery", self.now)
                    options = [(r, cart)]
                    break
        elif not options and closed:
            r = min(closed, key=lambda x: schedule.earliest([x], o["mode"] or "delivery", self.now))
            if cart := planner.compose(r, p, avoid=s["shown"]):
                preorder, options = schedule.earliest([r], o["mode"] or "delivery", self.now), [(r, cart)]
        if not options:
            if again and s["shown"]:
                s["shown"] = []
                return self.t("Других вариантов под эти условия не нашёл. Можно поменять бюджет, кухню или ограничения.",
                              "Бұл шарттарға басқа нұсқа таппадым. Бюджетті, асхананы не шектеулерді өзгертуге болады.")
            return self.nothing_fits()
        r, cart = options[0]
        s["cart"], s["stage"], s["upsell"], s["auto"] = cart, "proposed", None, True
        s["upsell_done"], s["dish"] = False, None
        s["shown"] = s["shown"] + list(cart)
        n = p.people
        head = (self.t(f"Тогда вот другой вариант, *{r}*: {self.reason(r)}.", f"Онда басқа нұсқа, *{r}*: {self.reason(r)}.") if again else
                self.t(f"Советую *{r}*: {self.reason(r)}.", f"*{r}* ұсынамын: {self.reason(r)}."))
        if closed and preorder is None and (p.cuisine or p.restaurant):
            skipped = [c for c in closed if names.index(c) < names.index(r)]
            if skipped:
                head = self.t(f"{skipped[0]} сейчас закрыт ({schedule.hours_text(skipped[0])}). ", f"{skipped[0]} қазір жабық ({schedule.hours_text(skipped[0])}). ") + head
        if preorder:
            when = schedule.when_text(preorder, self.now, s["lang"])
            head = self.t(f"*{r}* сейчас закрыт или не успеет к этому времени (часы: {schedule.hours_text(r)}). Ближайшее время заказа: {when}. Могу оформить предзаказ:",
                          f"*{r}* қазір жабық немесе үлгермейді (жұмыс уақыты: {schedule.hours_text(r)}). Ең жақын уақыт: {when}. Алдын ала тапсырыс рәсімдей аламын:")
        body = [head]
        per = self.t(f"Набор на {n} чел.:", f"{n} адамға жинақ:")
        body.append(per + "\n" + self.lines(cart))
        body.append(self.t(f"Итого {money(total(cart))}", f"Барлығы {money(total(cart))}")
                    + (self.t(f" при бюджете {money(p.budget)}.", f" (бюджет {money(p.budget)}).") if p.budget else "."))
        if n > 20:
            body.append(self.t("Для такой компании срок и наличие подтвердит оператор.", "Мұндай топ үшін мерзімді оператор растайды."))
        if w := self.warnings(cart):
            body.append(w)
        if len(options) > 1 and not again and not preorder:
            r2, c2 = options[1]
            body.append(self.t(f"Ещё вариант: {r2} ({self.reason(r2)}), там набор на {money(total(c2))}.", f"Тағы бір нұсқа: {r2} ({self.reason(r2)}), жинақ {money(total(c2))}."))
        body.append(self.t("Оформляем или показать другое?", "Рәсімдейміз бе, әлде басқасын көрсетейін бе?"))
        return "\n".join(body)

    def kitchen(self, r: str) -> str:
        return self.t(RESTAURANTS[r].cuisine, CUISINE_KK[r])

    def reason(self, r: str) -> str:
        p, bits = self.prefs, []
        base = self.kitchen(r)
        if p.cuisine and r in CUISINE_MAP[p.cuisine][0]:
            nm = self.t(*CUISINE_NAME[p.cuisine])
            bits.append(self.t(f"здесь есть {nm}" if nm not in base else base, f"мұнда {nm} бар"))
        else:
            bits.append(base)
        bits.append(RESTAURANTS[r].branches[0][0].split(", ул")[0])
        if p.kids and any(i.role == "kids" for i in planner.of(r)):
            bits.append(self.t("есть детское меню", "балалар мәзірі бар"))
        return ", ".join(bits)

    def too_cheap(self, low: dict) -> str:
        s, p = self.s, self.prefs
        k = next(iter(low))
        i = ITEMS[k]
        n = p.people or 1
        r = i.restaurant
        s["cart"], s["stage"], s["upsell_done"], s["auto"] = low, "proposed", False, True
        s["shown"] = [k]
        self.log("not_found", text=self.t("бюджет ", "бюджет ") + f"{p.budget} ₸ / {n}")
        extra = ""
        if not self.can_serve(r, self.wanted_time()):
            w = schedule.when_text(schedule.earliest([r], s["order"]["mode"] or "delivery", self.now), self.now, s["lang"])
            extra = self.t(f" Сейчас ресторан закрыт, ближайшее время: {w}.", f" Қазір жабық, ең жақын уақыт: {w}.")
        w = self.warnings(low)
        return self.t(
            f"На {money(p.budget)} накормить {n} чел. не получится, скидок придумывать не буду. Самый недорогой сытный вариант: "
            f"{i.title}{f' × {n}' if n > 1 else ''} в {r}, по {money(i.price)}, итого {money(total(low))}.{extra}",
            f"{money(p.budget)} {n} адамға жетпейді, жеңілдік ойлап таппаймын. Ең арзан тойымды нұсқа: "
            f"{i.title}{f' × {n}' if n > 1 else ''}, {r}, бір порциясы {money(i.price)}, барлығы {money(total(low))}.{extra}") + (
            "\n" + w if w else "") + self.t("\nОформляем?", "\nРәсімдейміз бе?")

    def nothing_fits(self) -> str:
        s, p = self.s, self.prefs
        s["cart"], s["stage"] = {}, "clarify"
        self.log("not_found", text=self.raw)
        if p.allergies or p.exclude or p.vegetarian:
            if p.restaurant or p.cuisine:
                self.setp(restaurant=None, cuisine=None)
                where = self.t("здесь", "мұнда")
                return self.t(f"По описаниям меню {where} не нашёл блюд, которые точно подходят под ваши ограничения. Поискать в других ресторанах группы?",
                              "Мәзір сипаттамасы бойынша шектеулеріңізге дәл келетін тағам таппадым. Басқа мейрамханалардан іздейін бе?")
            return self.t("Не нашёл блюд, которые точно подходят под эти ограничения. Лучше спросить оператора: напишите «оператор».",
                          "Бұл шектеулерге дәл келетін тағам таппадым. Оператордан сұраған дұрыс: «оператор» деп жазыңыз.")
        return self.t("Под такой бюджет здесь набора не собрать. Увеличить бюджет или посмотреть другой ресторан?",
                      "Бұл бюджетке мұнда жинақ шықпайды. Бюджетті көбейтеміз бе, әлде басқа мейрамхана қарайық па?")

    def recheck(self, about_spicy=True) -> str:
        """Гость добавил ограничение: проверяем уже собранный заказ."""
        s, p = self.s, self.prefs
        bad = {k: planner.why_not(ITEMS[k], p) for k in s["cart"] if not planner.allowed(ITEMS[k], p)}
        if not bad:
            txt = []
            if p.spicy is False and about_spicy:
                txt.append(self.t("Все блюда в заказе отмечены в меню как неострые, оператор это подтвердит.", "Тапсырыстағы барлық тағам мәзірде ащы емес деп белгіленген, оператор растайды."))
                hot = [i.title for i in planner.of(self.rests()[0]) if i.spicy and i.role in ("main", "soup")][:2]
                if hot:
                    txt.append(self.t(f"Не советую: {', '.join(hot)}, они острые.", f"Ұсынбаймын: {', '.join(hot)}, олар ащы."))
            elif p.spicy is True and about_spicy:
                hot = [i.title for i in map(ITEMS.get, s["cart"]) if i.spicy]
                if not hot:
                    s["shown"] = []
                    return self.propose()
            if w := self.warnings(s["cart"]):
                txt.append(w)
            if not txt:
                txt.append(self.t("Заказ подходит.", "Тапсырыс сәйкес келеді."))
            return "\n".join(txt) + "\n" + self.next_question()
        why = "; ".join(f"{ITEMS[k].title}: {', '.join(self.ing(x) for x in v)}" for k, v in bad.items())
        self.setp(restaurant=p.restaurant or self.rests()[0])
        s["shown"] = []
        return self.t(f"Прошлый вариант не подходит ({why}). ", f"Алдыңғы нұсқа келмейді ({why}). ") + self.propose()

    # ------------------------------------------------------------ конкретные блюда
    def mentions(self, item_id: str, p: Parsed) -> bool:
        return any(any(i.id == item_id for i in planner.search(d.text, ITEMS[item_id].restaurant, Prefs()).exact) for d in p.dishes)

    def want_dishes(self, p: Parsed) -> str:
        s, prefs = self.s, self.prefs
        s["auto"] = False
        cur = self.rests()[0] if s["cart"] else None
        adding = bool(s["cart"]) and (p.add or s["stage"] in ("upsell", "details", "confirm") or
                                      (s["stage"] == "proposed" and not (p.people or p.budget)))
        if adding and s["stage"] == "upsell":
            s["upsell"], s["stage"] = None, "details"      # гость выбрал своё, предложение снимаем
        common = None if adding or prefs.restaurant else self.common_restaurant(p.dishes)
        notes, chosen, asks = [], {}, []
        for d in p.dishes:
            rest = d.restaurant if d.restaurant in RESTAURANTS else None
            scope = rest or (cur if adding else None) or prefs.restaurant or common
            f = planner.search(d.text, scope, prefs)
            if not rest and scope and not f.exact:
                f2 = planner.search(d.text, None, prefs)
                if f2.exact or not f.partial:
                    if f2.exact:
                        notes.append(self.t(f"В {scope} «{d.text}» нет, но есть в других ресторанах группы. Доставка каждого ресторана считается отдельно.",
                                            f"{scope} мәзірінде «{d.text}» жоқ, бірақ топтың басқа мейрамханасында бар. Әр мейрамхананың жеткізуі бөлек есептеледі."))
                    f, scope = f2, None
            opts = f.exact
            if prefs.budget and opts and not adding:
                n = d.qty or 1
                cheap = [i for i in opts if i.price * n <= prefs.budget]
                if not cheap and prefs.people and prefs.people > 1 and not d.qty and opts[0].role in ("main", "platter") and len(p.dishes) == 1:
                    cheap = opts        # на компанию: полную сумму и превышение покажет group_dish
                if not cheap:
                    i = min(opts, key=lambda x: x.price)
                    s.update(cart={i.id: d.qty or 1}, stage="proposed", upsell_done=False)
                    return self.t(f"За {money(prefs.budget)} не получится, цены беру из меню. {i.title}{f' × {n}' if n > 1 else ''} в {i.restaurant} стоит {money(i.price * n)}. Оформляем?",
                                  f"{money(prefs.budget)} жетпейді, бағаны мәзірден аламын. {i.title}{f' × {n}' if n > 1 else ''} ({i.restaurant}) {money(i.price * n)} тұрады. Рәсімдейміз бе?")
                opts = cheap
            if not opts:
                why = self.not_here(d, rest, f)
                alt = (f.partial if f.partial and (f.partial[0].restaurant == rest or not f.elsewhere) else f.elsewhere) or f.partial
                if alt:
                    asks.append((d, alt, why))
                else:
                    notes.append(why)
                continue
            # группа людей и блюдо: «нас 5, хотим бешбармак»
            if prefs.people and prefs.people > 1 and not d.qty and not adding and opts[0].role in ("main", "platter") and len(p.dishes) == 1:
                return "\n".join(notes + [self.group_dish(d, opts)])
            q = [t for t in planner.tokens(d.text)]
            same = [i for i in opts if i.id in s["cart"]] if adding else []
            generic = len(q) == 1 and q[0] in planner.GROUPS and q[0] not in ("вод",)
            perfect = [i for i in opts if set(i.toks) <= set(q) or norm(i.name).strip("«» ") == norm(d.text)]
            sure = opts if len(opts) == 1 else perfect if len({i.restaurant for i in perfect}) == 1 and len(perfect) == 1 else []
            if len(same) == 1 and not generic:
                sure = same         # «ещё один лагман»: такой же, какой уже в заказе
            if generic and len(opts) > 1:
                sure = []           # «напитки есть?»: показываем список, а не выбираем за гостя
            elif not sure and scope and opts[0].role in ("drink", "side", "bread"):
                sure = [min(opts, key=lambda i: i.price)] if adding or len(p.dishes) > 1 else []
            if sure:
                i = sure[0]
                chosen[i.id] = d.qty or (prefs.people if prefs.people and i.role in ("main", "soup") and i.serves == 1 and not adding else 1) or 1
            else:
                asks.append((d, opts, ""))
        if chosen:
            if adding:
                for k, q in chosen.items():
                    s["cart"][k] = s["cart"].get(k, 0) + q
            else:
                s["cart"], s["upsell_done"], s["upsell"] = chosen, False, None
                s["stage"] = "proposed"
        if asks:
            s["queue"] = [{"opts": [[i.id, d.qty or 1] for i in self.spread(o)], "why": why} for d, o, why in asks]
            s["after"] = s["stage"] if s["cart"] else None
            got = self.t("Записал:\n", "Жаздым:\n") + self.lines(chosen) if chosen else ""
            return "\n".join(x for x in (*notes, got, self.ask_option()) if x)
        if not chosen:
            s["stage"] = "clarify" if not s["cart"] else s["stage"]
            return "\n".join(notes) + "\n" + (self.next_question() if s["cart"] else self.ask_basics())
        self.log("search", dish=", ".join(d.text for d in p.dishes))
        return "\n".join(notes + [self.after_change(p)])

    def common_restaurant(self, dishes: list) -> str | None:
        """Где есть больше всего из названных блюд: «лагман, чай и самса»."""
        if len(dishes) < 2:
            return None
        count = {}
        for d in dishes:
            if d.restaurant:
                continue
            for r in {i.restaurant for i in planner.search(d.text, None, self.prefs).exact}:
                count[r] = count.get(r, 0) + 1
        good = [r for r, c in count.items() if c >= 2]
        return min(good, key=lambda r: (not self.can_serve(r, self.wanted_time()), -count[r], planner.DEFAULT_ORDER.index(r)), default=None)

    def ask_option(self) -> str:
        """Следующий вопрос «что выбираете» из очереди."""
        s = self.s
        cur = s["queue"].pop(0)
        s["options"], s["stage"] = cur["opts"], "choose"
        return self.show_options(cur["why"])

    def while_choosing(self, p: Parsed) -> str:
        """Гость ещё не назвал номер, а говорит что-то своё: отвечаем по делу и не заваливаем тем же списком."""
        s = self.s
        ask = self.t("Какой вариант берём? Напишите номер.", "Қай нұсқаны аламыз? Нөмірін жазыңыз.")
        if p.allergies or p.exclude or p.vegetarian or p.spicy is not None:
            left = [o for o in s["options"] if planner.allowed(ITEMS[o[0]], self.prefs)]
            warn = self.warnings({k: 1 for k, _ in left}) if left else ""
            if not left:
                s["options"], s["queue"] = [], []
                s["stage"] = (s.get("after") or "proposed") if s["cart"] else "clarify"
                why = self.t("Тогда из этого списка вам ничего не подходит. ", "Онда бұл тізімнен сізге ештеңе келмейді. ")
                return why + (self.next_question() if s["cart"] else self.ask_basics())
            fewer = len(left) < len(s["options"])
            s["options"] = left
            head = self.t("Учёл, лишнее убрал.", "Ескердім, келмейтінін алып тастадым.") if fewer else self.t("Учёл, эти варианты подходят по описанию.", "Ескердім, сипаттамасы бойынша мына нұсқалар келеді.")
            return self.show_options(head) + (f"\n{warn}" if warn else "")
        if p.talk in ("taste", "enough"):
            rows = [f"{n}. {ITEMS[k].title}: {ITEMS[k].description.strip().rstrip('.') or self.t('описания в меню нет', 'мәзірде сипаттамасы жоқ')}"
                    + self.t(f", на {ITEMS[k].serves} чел.", f", {ITEMS[k].serves} адамға") for n, (k, _) in enumerate(s["options"], 1)]
            return self.t("Вот что о них сказано в меню:\n", "Мәзірде олар туралы былай жазылған:\n") + "\n".join(rows) + "\n" + ask
        if p.people:
            return self.t(f"Понял, вас {p.people}. ", f"Түсіндім, {p.people} адамсыз. ") + ask
        if p.other:
            return self.t("Могу поискать другое: напишите блюдо или кухню. А если что-то из списка подходит, просто номер.",
                          "Басқасын іздей аламын: тағамды не асхананы жазыңыз. Тізімнен бірдеңе ұнаса, нөмірін жазыңыз.")
        if p.mode or p.payment or p.clock or p.asap or p.in_minutes is not None:
            note = self.time_only(p) if p.clock or p.asap or p.in_minutes is not None else None
            return (note or self.t("Хорошо, учту.", "Жақсы, ескеремін.")) + " " + ask
        if p.yes:
            return ask
        if wish := unknown_wish(self.raw):
            self.log("not_found", text=wish)
            return self.t(f"«{wish}» в меню я не нашёл. ", f"«{wish}» мәзірден таппадым. ") + ask
        return self.t("Не совсем понял. ", "Толық түсінбедім. ") + ask

    def show_options(self, why="") -> str:
        s, rows = self.s, []
        for n, (k, _) in enumerate(s["options"], 1):
            i = ITEMS[k]
            rows.append(f"{n}. {i.title}{f' ({i.portion})' if i.portion else ''}, {i.restaurant} — {money(i.price)}" + self.closed_mark(i.restaurant))
        title = self.t("Ответьте номером" + (" или «нет»" if s["cart"] or why else "") + ":", "Нөмірін жазыңыз" + (" не «жоқ»" if s["cart"] or why else "") + ":")
        return "\n".join(x for x in (why, *rows, title) if x)

    def closed_mark(self, r: str) -> str:
        return "" if self.can_serve(r, self.wanted_time()) else self.t(" (сейчас закрыто)", " (қазір жабық)")

    def spread(self, opts: list) -> list:
        """До 5 вариантов: сначала открытые рестораны, без повторов одного и того же."""
        opts = sorted(opts, key=lambda i: bool(self.closed_mark(i.restaurant)))
        turn, seen = [], {}
        for i in opts:              # по очереди из каждого ресторана, а не пять блюд одного
            seen[i.restaurant] = seen.get(i.restaurant, 0) + 1
            turn.append((bool(self.closed_mark(i.restaurant)), seen[i.restaurant]))
        opts = [o for _, o in sorted(zip(turn, opts), key=lambda x: x[0])]
        return sorted(opts[:5], key=lambda i: (bool(self.closed_mark(i.restaurant)), i.price))

    def not_here(self, d, rest, f) -> str:
        self.log("not_found", text=d.text + (f" ({rest})" if rest else ""))
        name = d.text
        if f.filtered:
            i = f.filtered[0]
            why = ", ".join(self.ing(x) for x in planner.why_not(i, self.prefs))
            return self.t(f"{i.title} ({i.restaurant}) вам не подходит: {why}.", f"{i.title} ({i.restaurant}) сізге келмейді: {why}.")
        if rest:
            same_head = [i for i in f.partial if i.restaurant == rest]
            msg = self.t(f"В {rest} «{name}» нет" + ("." if same_head else f", это {self.kitchen(rest)}."),
                         f"{rest} мәзірінде «{name}» жоқ.")
            if not f.elsewhere:
                msg += self.t(" В меню всей группы точно такого тоже не нашёл.", " Топтың басқа мәзірінен де дәл осындайын таппадым.")
                if f.partial:
                    msg += self.t(" Есть похожее:", " Ұқсасы бар:")
            else:
                msg += self.t(" Зато есть в других ресторанах группы:", " Бірақ топтың басқа мейрамханаларында бар:")
            return msg
        if f.partial:
            return self.t(f"Точно «{name}» в меню нет. Есть похожее:", f"Мәзірде дәл «{name}» жоқ. Ұқсасы бар:")
        return self.t(f"«{name}» в меню наших ресторанов нет.", f"«{name}» біздің мейрамханалардың мәзірінде жоқ.")

    def group_dish(self, d, opts: list) -> str:
        """Одно блюдо на компанию: сравниваем рестораны и считаем порции."""
        s, p = self.s, self.prefs
        n, plans = p.people, []
        s["dish"] = d.text
        for r in dict.fromkeys(i.restaurant for i in opts):
            if self.can_serve(r, self.wanted_time()):
                items = [i for i in opts if i.restaurant == r and i.role in ("main", "platter") and i.id not in MISMATCH]
                if items:
                    plans.append((r, planner.cover(items, n)))
        if not plans:
            r = opts[0].restaurant
            w = schedule.when_text(schedule.earliest([r], s["order"]["mode"] or "delivery", self.now), self.now, s["lang"])
            s.update(cart=planner.cover([i for i in opts if i.restaurant == r], n), stage="proposed", upsell_done=False)
            return self.t(f"{r} сейчас закрыт, ближайшее время: {w}. Предзаказ:\n", f"{r} қазір жабық, ең жақын уақыт: {w}. Алдын ала тапсырыс:\n") + self.lines(s["cart"]) + \
                f"\n{self.t('Итого', 'Барлығы')} {money(total(s['cart']))}. " + self.t("Оформляем?", "Рәсімдейміз бе?")
        grams = lambda c: sum(ITEMS[k].grams * q for k, q in c.items())
        plans.sort(key=lambda x: total(x[1]) - 0.5 * grams(x[1]))
        if p.budget:
            fit = [x for x in plans if total(x[1]) <= p.budget]
            over = not fit
            plans = fit or sorted(plans, key=lambda x: total(x[1]))
        else:
            over = False
        r, cart = plans[0]
        s.update(cart=cart, stage="proposed", upsell_done=False, shown=list(cart))
        low = min(total(c) for _, c in plans)
        if total(cart) == low:
            why = (": у нас это выгоднее всего по цене", ": бағасы ең тиімді")
        else:       # дороже самого дешёвого выбираем только из-за веса порций
            why = (f": порции крупнее, а дороже самого дешёвого варианта всего на {money(total(cart) - low)}", f": порциясы үлкенірек, ең арзанынан {money(total(cart) - low)} ғана қымбат")
        self.log("search", dish=d.text, people=n, budget=p.budget)
        out = [self.t(f"На {n} чел. советую *{r}* ({self.kitchen(r)}){why[0]}." if len(plans) > 1 else
                      f"На {n} чел. подойдёт *{r}* ({self.kitchen(r)}).",
                      f"{n} адамға *{r}* ұсынамын{why[1] if len(plans) > 1 else ''}.")]
        out.append(self.lines(cart))
        out.append(f"{self.t('Итого', 'Барлығы')} {money(total(cart))}." + (self.t(f" Это выше бюджета {money(p.budget)}, дешевле такого на всех нет.", f" Бұл {money(p.budget)} бюджеттен жоғары, одан арзаны жоқ.") if over else ""))
        if len(plans) > 1:
            r2, c2 = plans[1]
            out.append(self.t("Для сравнения: ", "Салыстыру үшін: ") + f"{r2}, " + ", ".join(f"{ITEMS[k].title} × {q}" for k, q in c2.items()) + f", {money(total(c2))}.")
        if w := self.warnings(cart):
            out.append(w)
        out.append(self.t("Оформляем?", "Рәсімдейміз бе?"))
        return "\n".join(out)

    def pick_option(self) -> list | None:
        t = clean(self.raw)[0]
        words = {"перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5, "биринши": 1, "екинши": 2, "ушинши": 3}
        opts = self.s["options"]
        nums = [int(x) for x in re.findall(r"(?<!\d)([1-5])(?!\d)", t)] if len(t) <= 14 else []
        nums += [v for k, v in words.items() if k in t]
        got = [opts[n - 1] for n in dict.fromkeys(nums) if n <= len(opts)]
        if got:
            return got
        q = set(planner.tokens(t))
        ranked = [(len(q & set(ITEMS[k].toks)), [k, n]) for k, n in opts]
        top = max((x[0] for x in ranked), default=0)
        best = [o for c, o in ranked if c == top and c]
        if len(best) == 1:
            return best
        if len(opts) == 1 and parse(self.raw).yes:
            return [opts[0]]
        return None

    def add_items(self, picked: list) -> str:
        s = self.s
        had = bool(s["cart"])
        for k, q in picked:
            n = self.prefs.people
            if q == 1 and n and n > 1 and ITEMS[k].role in ("main", "soup") and ITEMS[k].serves == 1 and not had:
                q = n
            s["cart"][k] = s["cart"].get(k, 0) + q
        if s.get("queue"):
            s["after"] = s.get("after") or "proposed"
            return self.t("Записал. ", "Жаздым. ") + self.ask_option()
        s["options"], s["stage"] = [], s.get("after") or "proposed"
        if not had:
            s["upsell_done"] = False
        return self.after_change(None)

    def remove_items(self, p: Parsed) -> str:
        s, gone = self.s, []
        for d in p.dishes:
            ids = {i.id for i in planner.search(d.text, None, Prefs()).exact}
            for k in [k for k in s["cart"] if k in ids]:
                gone.append(ITEMS[k].title)
                del s["cart"][k]
        if not gone:
            return self.t("Такого в заказе нет. ", "Тапсырыста ондай жоқ. ") + self.next_question()
        if not s["cart"]:
            s["stage"] = "clarify"
            return self.t(f"Убрал: {', '.join(gone)}. Заказ пуст, что подобрать?", f"Алып тастадым: {', '.join(gone)}. Тапсырыс бос, не таңдайық?")
        s["upsell_done"] = True
        return self.t(f"Убрал: {', '.join(gone)}.\n", f"Алып тастадым: {', '.join(gone)}.\n") + self.after_change(None)

    def after_change(self, p) -> str:
        s, pr = self.s, self.prefs
        cart = s["cart"]
        out = [self.t("Ваш заказ:", "Тапсырысыңыз:"), self.lines(cart), f"{self.t('Итого', 'Барлығы')} {money(total(cart))}."]
        if pr.budget and total(cart) > pr.budget:
            out.append(self.t(f"Это на {money(total(cart) - pr.budget)} выше бюджета.", f"Бұл бюджеттен {money(total(cart) - pr.budget)} артық."))
        if len(self.rests()) > 1:
            out.append(self.t("Рестораны разные, доставка считается отдельно для каждого.", "Мейрамханалар әртүрлі, жеткізу әрқайсысына бөлек есептеледі."))
        want = self.wanted_time()
        if want and (note := self.check_time()):
            return "\n".join(x for x in (*out, self.warnings(cart), note) if x)
        shut = [r for r in self.rests() if not self.can_serve(r, want)]
        if shut:
            w = schedule.when_text(schedule.earliest(self.rests(), s["order"]["mode"] or "delivery", self.now), self.now, s["lang"])
            s["order"]["time"] = None
            out.append(self.t(f"Сейчас {', '.join(shut)} не примет заказ ({'; '.join(schedule.hours_text(r) for r in shut)}). Ближайшее время: {w}.",
                              f"Қазір {', '.join(shut)} тапсырыс қабылдамайды ({'; '.join(schedule.hours_text(r) for r in shut)}). Ең жақын уақыт: {w}."))
        if w := self.warnings(cart):
            out.append(w)
        if s["stage"] == "proposed" and p is not None:
            if note := self.take_time(p):
                return "\n".join(out + [note])
        if s["stage"] == "confirm":
            s["stage"] = "details"
        out.append(self.next_question())
        return "\n".join(out)

    # ------------------------------------------------------------ допродажа
    def offer_upsell(self) -> str | None:
        s, p = self.s, self.prefs
        if s["upsell_done"]:
            return None
        s["upsell_done"] = True
        o, need = s["order"], 0
        if o["mode"] == "delivery" and len(self.rests()) == 1:
            need = max(0, FREE_FROM[o["zone"] or "city"] - total(s["cart"]))
        item = planner.upsell(s["cart"], p, need)
        if not item:
            return None
        s["upsell"], s["stage"] = item.id, "upsell"
        new = total(s["cart"]) + item.price
        txt = self.t(f"К этому подойдёт {item.title}, {money(item.price)}. Добавить? Получится {money(new)}.", f"Бұған {item.title} жарасады, {money(item.price)}. Қосайық па? Барлығы {money(new)} болады.")
        if p.budget and new > p.budget:
            txt += self.t(f" Это на {money(new - p.budget)} выше вашего бюджета, поэтому решайте сами.", f" Бұл бюджеттен {money(new - p.budget)} артық, өзіңіз шешіңіз.")
        if need and item.price >= need:
            z = o["zone"] or "city"
            txt += self.t(f" Зато доставка {'по городу' if z == 'city' else 'за город'} станет бесплатной (от {money(FREE_FROM[z])}).",
                          f" Есесіне {'қала ішінде' if z == 'city' else 'қала сыртына'} жеткізу тегін болады ({money(FREE_FROM[z])} бастап).")
        return txt

    # ------------------------------------------------------------ время
    def wanted_time(self) -> datetime | None:
        t = self.s["order"]["time"]
        return datetime.fromisoformat(t) if t else None

    def can_serve(self, r: str, want: datetime | None) -> bool:
        """Можно ли сделать заказ: к названному времени или в ближайший час-полтора."""
        mode = self.s["order"]["mode"]
        modes = [mode] if mode else ["delivery", "pickup"]
        if want:
            return any(schedule.feasible([r], m, want, self.now) for m in modes)
        soon = self.now + timedelta(minutes=70)
        return any(schedule.earliest([r], m, self.now) <= soon for m in modes)

    def resolve_time(self, p: Parsed) -> datetime | None:
        if p.in_minutes is not None:
            return self.now + timedelta(minutes=p.in_minutes)
        if not p.clock:
            return None
        h, m = map(int, p.clock.split(":"))
        base = self.now.replace(hour=0, minute=0) + timedelta(days=1 if p.tomorrow else 0)
        opts = [base.replace(hour=h, minute=m)]
        if not p.clock_exact and h < 12:
            opts.append(base.replace(hour=h + 12, minute=m))
        future = [t for t in opts if t >= self.now]
        if future:
            good = [t for t in future if self.s["cart"] and schedule.feasible(self.rests(), self.s["order"]["mode"], t, self.now)]
            return (good or future)[0]
        t = opts[-1]
        # «к 01:00», сказанное вечером, это уже следующие сутки
        return t + timedelta(days=1) if (self.now - t) > timedelta(hours=12) else t

    def time_only(self, p: Parsed) -> str | None:
        """Время назвали раньше, чем выбрали еду."""
        t = self.resolve_time(p)
        if not t:
            return None
        if t < self.now + timedelta(minutes=60):
            w = schedule.when_text(schedule.earliest(["AFSONA"], self.s["order"]["mode"] or "delivery", self.now), self.now, self.s["lang"])
            return self.t(f"Так быстро не успеем: на приготовление и доставку нужно не меньше 60 минут. Ближайшее время: {w}.",
                          f"Бұлай тез үлгермейміз: дайындау мен жеткізуге кемінде 60 минут керек. Ең жақын уақыт: {w}.")
        self.s["order"]["time"] = t.isoformat()
        return None

    def take_time(self, p: Parsed | None) -> str | None:
        """Записывает время. Возвращает текст, если к нему не успеть."""
        o = self.s["order"]
        if p is None:
            return None
        if p.asap and not p.clock and p.in_minutes is None:
            o["time"] = schedule.earliest(self.rests(), o["mode"] or "delivery", self.now).isoformat()
            return None
        t = self.resolve_time(p)
        if not t:
            return self.check_time()
        o["time"] = t.isoformat()
        return self.check_time()

    def check_time(self) -> str | None:
        """Проверяет сохранённое время: оно могло устареть, пока гость думал."""
        o, t = self.s["order"], self.wanted_time()
        if not t or not self.s["cart"] or schedule.feasible(self.rests(), o["mode"], t, self.now):
            return None
        mode = o["mode"] or "delivery"
        near = schedule.earliest(self.rests(), mode, self.now, after=t if t > self.now else None)
        lang = self.s["lang"]
        w, hm = schedule.when_text(near, self.now, lang), t.strftime("%H:%M")
        if t < self.now + timedelta(minutes=60):
            why = self.t(f"К {hm} не успеем: на приготовление и доставку нужно не меньше 60 минут.", f"{hm} үлгермейміз: дайындау мен жеткізуге кемінде 60 минут керек.")
        elif mode == "delivery" and schedule.feasible(self.rests(), "pickup", t, self.now):
            why = self.t(f"В {hm} доставка не работает (10:00–24:00), возможен только самовывоз.", f"{hm} жеткізу жұмыс істемейді (10:00–24:00), тек өзіңіз алып кете аласыз.")
        else:
            hrs = "; ".join(f"{r}: {schedule.hours_text(r)}" for r in self.rests())
            why = self.t(f"К {hm} ресторан не сможет: часы работы {hrs}.", f"{hm} мейрамхана үлгермейді: жұмыс уақыты {hrs}.")
        o["time"] = None
        self.s["suggest"] = near.isoformat()
        self.s["stage"] = "details"
        return why + self.t(f" Ближайшее реальное время: {w}. Подходит?", f" Ең жақын нақты уақыт: {w}. Келе ме?")

    def bare_hour(self) -> str | None:
        m = re.fullmatch(r"\D{0,12}(\d{1,2})(?:[:.\s](\d\d))?\D{0,6}", self.raw)
        if m and int(m.group(1)) < 24:
            return f"{int(m.group(1)):02d}:{m.group(2) or '00'}"
        return None

    # ------------------------------------------------------------ оформление
    def missing(self) -> str | None:
        o = self.s["order"]
        if not o["mode"]:
            return "mode"
        if o["mode"] == "delivery":
            if not o["zone"]:
                return "zone"
            if not o["address"]:
                return "address"
        if not o["time"]:
            return "time"
        if o["mode"] == "pickup" and not o["branch"] and any(len(schedule.open_branches(r, self.wanted_time())) > 1 for r in self.rests()):
            return "branch"
        if not o["payment"]:
            return "payment"
        return None

    def pick_branch(self) -> bool:
        t = norm(self.raw)
        for r in self.rests():
            for a, *_ in RESTAURANTS[r].branches:
                if a.split(", ")[1].lower() in t:
                    self.s["order"]["branch"] = a
                    return True
        return False

    def next_question(self) -> str:
        s, o = self.s, self.s["order"]
        if s["stage"] == "choose":
            return self.t("Ответьте номером варианта.", "Нұсқа нөмірін жазыңыз.")
        if s["stage"] == "proposed":
            return self.t("Оформляем?", "Рәсімдейміз бе?")
        if s["stage"] == "upsell" and s["upsell"]:
            i = ITEMS[s["upsell"]]
            return self.t(f"{i.title}, {money(i.price)}: добавить, да или нет?", f"{i.title}, {money(i.price)}: қосамыз ба, иә не жоқ?")
        s["stage"] = "details"
        if s.get("suggest") and not o["time"]:
            near = datetime.fromisoformat(s["suggest"])
            p = parse(self.raw)
            if p.yes and schedule.feasible(self.rests(), o["mode"] or "delivery", near, self.now):
                o["time"], s["suggest"] = s["suggest"], None
        if note := self.check_time():
            return note
        miss = self.missing()
        if miss == "mode":
            return self.t("Доставка или самовывоз?", "Жеткізу керек пе, әлде өзіңіз алып кетесіз бе?")
        if miss == "zone":
            low = total(s["cart"])
            hint = self.t(f" По городу доставка бесплатна от {money(FREE_FROM['city'])}, за город от {money(FREE_FROM['suburb'])}.",
                          f" Қала ішінде {money(FREE_FROM['city'])} бастап, қала сыртына {money(FREE_FROM['suburb'])} бастап тегін.")
            ask = self.t("Доставка по городу или за город (Нур-Сити, Келешек, Заречный, пригород)?", "Жеткізу қала ішінде ме, әлде қала сыртына ма (Нұр-Сити, Келешек, Заречный)?")
            return ask + (hint if low < FREE_FROM["suburb"] else "") + ("" if o["address"] else self.t(" И напишите адрес.", " Мекенжайды да жазыңыз."))
        if miss == "address":
            return self.t("Напишите адрес: улица, дом, квартира (для демо подойдёт вымышленный).", "Мекенжайды жазыңыз: көше, үй, пәтер (демо үшін ойдан шығарылғаны жарайды).")
        if miss == "time":
            near = schedule.when_text(schedule.earliest(self.rests(), o["mode"], self.now), self.now, s["lang"])
            return self.t(f"К какому времени? Самое раннее: {near}.", f"Қай уақытқа? Ең ертесі: {near}.")
        if miss == "branch":
            r = next(r for r in self.rests() if len(schedule.open_branches(r, self.wanted_time())) > 1)
            return self.t(f"Где заберёте {r}: ", f"{r} қай жерден аласыз: ") + self.t(" или ", " әлде ").join(schedule.open_branches(r, self.wanted_time())) + "?"
        if miss in ("payment", None) and not s["upsell_done"] and (offer := self.offer_upsell()):
            return offer        # одна допродажа на заказ, даже если этапы шли в другом порядке
        if miss == "payment":
            return self.t("Как оплатите: Kaspi, карта или наличные? Оплата в демо имитируется.", "Қалай төлейсіз: Kaspi, карта әлде қолма-қол? Демода төлем шартты.")
        s["stage"] = "confirm"
        return self.summary()

    def delivery_lines(self) -> list[str]:
        o, out = self.s["order"], []
        if o["mode"] != "delivery":
            return out
        limit = FREE_FROM[o["zone"]]
        many = len(self.rests()) > 1
        for r, sm in by_restaurant(self.s["cart"]).items():
            nm = f" {r}" if many else ""
            if sm >= limit:
                out.append(self.t(f"Доставка{nm}: бесплатно", f"Жеткізу{nm}: тегін"))
            else:
                out.append(self.t(f"Доставка{nm}: от {money(COURIER_FROM)}, точную цену назовёт оператор (бесплатно от {money(limit)}, не хватает {money(limit - sm)})",
                                  f"Жеткізу{nm}: {money(COURIER_FROM)} бастап, нақты бағаны оператор айтады ({money(limit)} бастап тегін, {money(limit - sm)} жетпейді)"))
        return out

    def summary(self) -> str:
        s, o = self.s, self.s["order"]
        t = self.wanted_time()
        out = [self.t("Проверьте заказ:", "Тапсырысты тексеріңіз:"), self.lines(s["cart"])]
        out += self.delivery_lines()
        zone = self.t(*(("по городу", "қала ішінде") if o["zone"] == "city" else ("за город", "қала сыртына")))
        if o["mode"] == "delivery":
            out.append(self.t(f"Адрес: {o['address']} ({zone})", f"Мекенжай: {o['address']} ({zone})"))
        else:
            for r in self.rests():
                br = schedule.open_branches(r, t)
                out.append(self.t("Самовывоз: ", "Өзіңіз аласыз: ") + f"{r}, {o['branch'] if o['branch'] in br else br[0]}")
        out.append(self.t("Время: ", "Уақыты: ") + schedule.when_text(t, self.now, s["lang"]))
        out.append(self.t("Оплата: ", "Төлем: ") + self.t(*PAY[o["payment"]]) + self.t(" (имитация)", " (шартты)"))
        paid = o["mode"] == "delivery" and any(v < FREE_FROM[o["zone"]] for v in by_restaurant(s["cart"]).values())
        out.append(self.t(f"*Итого за блюда: {money(total(s['cart']))}*" + (" + доставка" if paid else ""), f"*Тағамдар: {money(total(s['cart']))}*" + (" + жеткізу" if paid else "")))
        if w := self.warnings(s["cart"]):
            out.append(w)
        out.append(self.t("Всё верно? Ответьте «да», и я передам заказ оператору.", "Бәрі дұрыс па? «Иә» деп жазыңыз, операторға жіберемін."))
        return "\n".join(out)

    def finish(self) -> str:
        s, o, p = self.s, self.s["order"], self.prefs
        if note := self.check_time():
            return note
        notes = []
        if p.allergies:
            notes.append("АЛЛЕРГИЯ: " + ", ".join(p.allergies) + ". Проверить состав на кухне")
        if p.exclude:
            notes.append("Без: " + ", ".join(p.exclude))
        if p.vegetarian:
            notes.append("Вегетарианское")
        if p.spicy is False:
            notes.append("Неострое")
        notes += [f"{ITEMS[k].title}: название и описание расходятся" for k in s["cart"] if k in MISMATCH]
        self.log("order", cart=dict(s["cart"]), total=total(s["cart"]), delivery=self.delivery_ru(), notes=notes,
                 people=p.people, **{k: v for k, v in o.items()})
        s["stage"] = "done"
        return self.t("Готово! Заказ {order_no} передан оператору. Он проверит заказ и подтвердит итоговую цену. Приятного аппетита!",
                      "Дайын! {order_no} тапсырысы операторға жіберілді. Ол тексеріп, соңғы бағаны растайды. Ас болсын!")

    def delivery_ru(self) -> list[str]:
        lang, self.s["lang"] = self.s["lang"], "ru"
        try:
            return self.delivery_lines()
        finally:
            self.s["lang"] = lang
