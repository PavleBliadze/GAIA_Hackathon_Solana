"""Match typed catalog fields; keep approximate suggestions separate from exact matches."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

STOP = set("მინდა მჭირდება მსურს გთხოვ გთხოვთ გამარჯობა გამარჯობათ ყიდვა შეძენა ვიყიდო მიყიდე იყიდე მომიძებნე მიპოვე მაპოვნინე მირჩიე მირჩიეთ მაჩვენე მაჩვენეთ გაქვთ გაქვს გაქვთო შეგიძლიათ დამეხმარეთ შეიძლება მინდააა არის რა რომ და ან თუ ერთი რამე რაღაც ახალი კარგი იაფი იაფიანი ყველაზე ფასად ღირს ფასი მომეცით შემომთავაზე შემომთავაზეთ ვარიანტი ვარიანტები i want need would like a an the please buy show me find some cheap cheapest price of do you have can could to for".split())

# Canonical terms cover Georgian inflections, familiar synonyms and transliteration.
GROUPS = {
    "kettle": "ჩაიდანი ჩაიდნები ჩაიდნის ჩაიდნებს ჩაიდნებით ჩაიდანი ჩაიდნი ჩაიდან kettle kettles chaidani chaidnebi მადუღარა",
    "bulb": "ნათურა ნათურები ნათურის ნათურას ნათურებს ლამპა ლამპები bulb bulbs lamp lamps natura",
    "microwave": "მიკროტალღური მიკროტალღოვანი microwave microwaves mikroტალღური",
    "paracetamol": "პარაცეტამოლი პარაცეტამოლის პარაცეტამოლს paracetamol paracetamoli acetaminophen",
    "ibuprofen": "იბუპროფენი იბუპროფენის იბუპროფენს ibuprofen ibuprofeni",
    "amoxicillin": "ამოქსიცილინი ამოქსიცილინის amoxicillin amoqsicilini",
    "vitamin": "ვიტამინი ვიტამინები ვიტამინის vitamin vitamins vitamini",
    "tea": "ჩაი ჩაის ჩაით tea chai",
    "chamomile": "გვირილა გვირილის chamomile gvirila",
    "water": "წყალი წყლის water wyali tskali",
    "thermometer": "თერმომეტრი თერმომეტრის თერმომეტრები thermometer thermometers termometri",
    "tonometer": "ტონომეტრი ტონომეტრის წნევა წნევის tonometer tonometri",
    "soap": "საპონი საპნის საპნები soap soaps saponi",
    "baby": "საბავშვო ბავშვის baby kids child",
    "xiaomi": "შაომი სიაომი შიაომი xiaomi",
    "gorenje": "გორენია გორენიე gorenje",
    "braun": "ბრაუნი ბრაუნის braun",
    "electric": "ელექტრო ელექტრული ელექტრონული electric electrical",
    "white": "თეთრი თეთრ white",
    "black": "შავი შავ black",
    "mg": "მგ მილიგრამი mg",
    "l": "ლ ლიტრი ლიტრიანი ლიტრის l liter litres litre",
}
ALIASES = {word: canonical for canonical, words in GROUPS.items() for word in words.split()}
PHRASES = {
    "წნევის აპარატი": "tonometer", "წნევის საზომი": "tonometer", "blood pressure monitor": "tonometer",
    "სიცხის საზომი": "thermometer", "წყლის მადუღარა": "kettle",
}
CATEGORY_WORDS = {
    "kettle": {"kettle"},
    "household": {"bulb", "საყოფაცხოვრებო", "განათება", "სანათი"},
    "appliance": {"microwave", "ტექნიკა", "ღუმელი", "მაცივარი", "ტოსტერი", "ბლენდერი", "ყავის", "coffee", "fridge", "toaster", "blender", "oven", "ტელეფონი", "phone", "ტელევიზორი", "tv", "მტვერსასრუტი", "vacuum"},
    "medicine": {"paracetamol", "ibuprofen", "amoxicillin", "vitamin", "მედიკამენტი", "მედიკამენტები", "მედიკამენტების", "წამალი", "წამლის", "წამლები", "medicine", "medication", "მედიკამენტ", "ასპირინი", "aspirin", "ნუროფენი", "nurofen"},
    "grocery": {"tea", "chamomile", "water", "სურსათი", "საკვები", "საჭმელი", "პური", "რძე", "შაქარი", "ყავა", "bread", "milk", "food", "groceries", "sugar"},
    "health_device": {"thermometer", "tonometer", "სამედიცინო"},
    "kids": {"baby", "soap", "სათამაშო", "სათამაშოები", "toy", "toys", "ძიძა"},
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return re.sub(r"(?<=[a-z0-9])-(?:ის|ს|ით|ში|ზე)\b", "", text)


def terms(text: str, *, drop_stop: bool = True) -> list[str]:
    text = normalize(text)
    for phrase, replacement in sorted(PHRASES.items(), key=lambda x: -len(x[0])):
        text = text.replace(phrase, replacement)
    words = re.findall(r"\w+(?:[.,]\d+)?", text)
    def canonical(w):
        if w in ALIASES:
            return ALIASES[w]
        if re.fullmatch(r"[ა-ჰ]+", w):
            for alias, value in ALIASES.items():
                if same_word(w, alias):
                    return value
        return w.replace(",", ".")
    return list(dict.fromkeys(canonical(w) for w in words if not drop_stop or w not in STOP))


def same_word(query: str, word: str) -> bool:
    if query == word:
        return True
    # Georgian cases often append a suffix to the stem; do not use substring
    # matching (ჩაი must never match ჩაიდანი).
    if re.fullmatch(r"[ა-ჰ]+", query) and re.fullmatch(r"[ა-ჰ]+", word):
        def stem(s):
            for suffix in ("ებისთვის", "ების", "ები", "ისთვის", "ის", "ით", "ზე", "ში", "ს", "ი"):
                if s.endswith(suffix) and len(s) - len(suffix) >= 4:
                    return s[:-len(suffix)]
            return s
        return stem(query) == stem(word)
    return False


def categories_for(query: str) -> set[str]:
    words = terms(query)
    return {cat for cat, hints in CATEGORY_WORDS.items() if any(same_word(w, h) for w in words for h in hints)}


def rank_products(products: list[dict], query: str) -> tuple[list[dict], list[dict]]:
    """All explicit terms must match for an exact result. Other hits need a choice."""
    wanted = terms(query)
    categories = categories_for(query)
    exact, related = [], []
    for p in products:
        typed = " ".join([p["title_ka"], p.get("title_en", ""), p["sku"], *p.get("tags", [])])
        words = terms(typed, drop_stop=False)
        fuzzy_words = words + re.findall(r"\w+", normalize(typed))
        matched = sum(any(same_word(q, w) for w in words) for q in wanted)
        if not wanted or matched == len(wanted):
            exact.append(p)
            continue
        fuzzy = sum(any(len(q) >= 4 and len(w) >= 4 and not any(c.isdigit() for c in q + w)
                        and SequenceMatcher(None, q, w).ratio() >= .82 for w in fuzzy_words) for q in wanted)
        score = matched * 3 + fuzzy + (2 if p["category"] in categories else 0)
        if score:
            related.append((score, p))
    related.sort(key=lambda x: -x[0])
    return exact, [p for _, p in related]
