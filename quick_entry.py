"""Match short English and Chinese checkout phrases against the current catalog."""
import re
import unicodedata
from difflib import SequenceMatcher

CHINESE_DIGITS = dict(zip("零一二三四五六七八九", range(10)), 两=2, 〇=0)
PLACES = {"十": 10, "百": 100, "千": 1000}
ENGLISH = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(), range(21)))
COUNT = r"(?:\d+|[零〇一二两三四五六七八九十百千]+)"
UNIT = r"(?:个|件|杯|只|瓶|包|盒|袋|份|本|张|把|套|支|双|根|块|斤|台|条|组|盘|罐)"
EN_COUNT = r"(?:" + "|".join(ENGLISH) + r"|\d+)"
PREFIX_ZH = re.compile(rf"^({COUNT})\s*{UNIT}\s*(.+)$")
SUFFIX_ZH = re.compile(rf"^(.+?)\s*({COUNT})\s*{UNIT}$")
PREFIX_EN = re.compile(rf"^({EN_COUNT})(?:\s*[x×*]\s*|\s+)(.+)$", re.I)
SUFFIX = re.compile(rf"^(.+?)(?:\s*[x×*]\s*|\s+)({EN_COUNT})$", re.I)
COMMAND = re.compile(r"^(?:请帮我加上|请帮我加|帮我加上|帮我加|我想要|给我来|给我|我要|来|please add\s+|add\s+)", re.I)


def key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def number(value):
    value = value.casefold()
    if value.isdecimal():
        return int(value)
    if value in ENGLISH:
        return ENGLISH[value]
    if all(c in CHINESE_DIGITS for c in value):
        return int("".join(str(CHINESE_DIGITS[c]) for c in value))
    total, digit = 0, None
    for c in value:
        if c in PLACES:
            total += (1 if digit is None else digit) * PLACES[c]
            digit = None
        else:
            digit = CHINESE_DIGITS[c]
    return total + (digit or 0)


def item_and_count(phrase, exact_names):
    phrase = phrase.strip()
    if key(phrase) in exact_names:
        return phrase, 1
    phrase = COMMAND.sub("", phrase, count=1).strip()
    if key(phrase) in exact_names:
        return phrase, 1
    for pattern, quantity_first in ((PREFIX_ZH, True), (SUFFIX_ZH, False),
                                    (PREFIX_EN, True), (SUFFIX, False)):
        match = pattern.fullmatch(phrase)
        if match:
            count, name = match.groups() if quantity_first else match.groups()[::-1]
            return name.strip(), number(count)
    return phrase, 1


# Measurements and clothing sizes describe a variant, while count words describe the order.
VARIANT = re.compile(
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+)\s*(?:毫升|千克|公斤|毫克|厘米|毫米|英寸|克|升|码|ml\b|kg\b|mg\b|cm\b|mm\b|oz\b|g\b|l\b)"
    r"|(?<![a-z])(?:xxxl|xxl|xl|xs|[sml])\s*码|(?:黑|白|红|粉|蓝|绿|紫|灰|黄|棕)色",
    re.I
)
BARE_CN_PREFIX = re.compile(rf"^({COUNT})\s*([\u3400-\u9fff].*)$")
BARE_CN_SUFFIX = re.compile(rf"^(.*[\u3400-\u9fff])\s*({COUNT})$")


def split_line(phrase, exact_names):
    raw = phrase.strip()
    if key(raw) in exact_names:
        return raw, 1, ""
    # Remove an explicit count first so a trailing quantity stays out of the notes.
    name, qty = (raw, 1) if VARIANT.match(raw) else item_and_count(raw, exact_names)
    if key(name) in exact_names:
        return name, qty, ""
    parts = re.split(r"\s*(?:规格|复核说明|\bspec\b)\s*[:：]?\s*", name, maxsplit=1, flags=re.I)
    spec = parts[1].strip() if len(parts) == 2 else ""
    name = parts[0].strip()
    if key(name) not in exact_names:
        measurements = VARIANT.findall(name)
        remainder = VARIANT.sub(" ", name).strip()
        if measurements and remainder:
            name = remainder
            spec = " ".join([*map(str.strip, measurements), spec]).strip()
    if qty == 1 and key(name) not in exact_names:
        for pattern, first in ((PREFIX_ZH, True), (SUFFIX_ZH, False),
                               (PREFIX_EN, True), (SUFFIX, False),
                               (BARE_CN_PREFIX, True), (BARE_CN_SUFFIX, False)):
            match = pattern.fullmatch(name)
            if match:
                qty_text, name = match.groups() if first else match.groups()[::-1]
                qty = number(qty_text)
                break
    return name.strip(), qty, spec


def typo_score(term, name):
    if min(len(term),len(name)) < 2:
        return 0
    if len(term) > 64 or len(name) > 160:
        return 0
    ratio = SequenceMatcher(None, term, name).ratio()
    # A mistyped abbreviated name can still resemble a consecutive part of a longer SKU.
    if len(term) <= len(name) and len(term) <= 12:
        for start in range(len(name)-len(term)+1):
            segment = name[start:start+len(term)]
            if sum(a != b for a,b in zip(term,segment)) == 1:
                return max(ratio, 0.72)
    return ratio


def catalog_phrases(chunk, catalog):
    """Split adjacent product/quantity pairs only if the entire phrase can be accounted for."""
    names = sorted({p["name"] for _, p in catalog if p["name"].casefold() in chunk.casefold()}, key=len, reverse=True)
    if not names:
        return [chunk]
    names_pattern = "(?:" + "|".join(re.escape(n) for n in names) + ")"
    count_pattern = rf"{COUNT}\s*{UNIT}?"
    for pattern in (rf"{names_pattern}\s*{count_pattern}", rf"{count_pattern}\s*{names_pattern}"):
        pairs = re.findall(pattern, chunk, flags=re.I)
        if len(pairs)>1 and key("".join(pairs)) == key(chunk):
            return pairs
    return [chunk]


def match_entries(text, products):
    catalog = [(key(p["name"]), dict(p)) for p in products]
    exact_names = {name for name, _ in catalog}
    phrases = []
    for chunk in re.split(r"[,，、;；\n。!?！？]+", unicodedata.normalize("NFKC", text)):
        chunk = chunk.strip().rstrip(".")
        if not chunk:
            continue
        name, _ = item_and_count(chunk, exact_names)
        if key(name) in exact_names:
            phrases.append(chunk)
        else:
            for part in re.split(r"\s+(?:and|plus)\s+|还有|以及|再加(?:上)?|然后加|和|\s*\+\s*", chunk, flags=re.I):
                phrases.extend(catalog_phrases(part, catalog))
    result = []
    for phrase in phrases:
        if not phrase.strip():
            continue
        name, qty, spec = split_line(phrase, exact_names)
        term = key(name)
        if not term:
            continue
        ranked = []
        for normalized, product in catalog:
            if normalized == term:
                score = 4
            elif term in normalized or (term.endswith("s") and len(term)>3 and term[:-1] in normalized):
                score = 3
            elif len(term) >= 2:
                score = typo_score(term, normalized)
                if score < 0.70:
                    continue
            else:
                continue
            ranked.append((score, product))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]["name"], pair[1]["id"]))
        best = [product for score, product in ranked if score == ranked[0][0]]
        selected = best[0]["id"] if len(best) == 1 and ranked[0][0] >= 3 and best[0]["stock"] > 0 else None
        result.append({"name": name, "qty": qty, "spec": spec, "typo": bool(ranked and ranked[0][0] < 1), "selected": selected,
                       "options": [p for _, p in ranked[:12]]})
    return result
