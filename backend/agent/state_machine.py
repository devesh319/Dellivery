"""Local parsing and decision rules. A confirmation must agree with the pending proposal."""

import re
from datetime import date, timedelta

from backend.agent.prompts import localized
from backend.safety.pii import normalized, strip_contact_pii

SLOTS = {
    "morning": ("morning", "सुबह", "subah", "காலை"),
    "afternoon": ("afternoon", "दोपहर", "dopahar", "மதியம்"),
    "evening": ("evening", "शाम", "shaam", "மாலை"),
}
_SLOT_WORDS = {
    word: slot for slot, variants in SLOTS.items() for word in variants
} | dict.fromkeys(("night", "raat", "रात", "இரவு"), "invalid")
_SLOT_MENTION = re.compile(
    r"(?<!\w)(?P<slot>" + "|".join(_SLOT_WORDS) + r")(?:யில்|க்கு|யில|ல|வில்)?(?!\w)"
)
_REJECTS_NEXT_SLOT = re.compile(
    r"(?<!\w)(?:not(?:\s+in(?:\s+the)?)?|no|instead of|rather than|except)\s+$"
)
_REJECTS_PREVIOUS_SLOT = re.compile(
    r"^\s*(?:(?:में|को|ko|mein|ல|வில்)\s+)?"
    r"(?:(?:doesn['’]t|won['’]t|does not|will not)\s+work|"
    r"नहीं|नही|मत|की जगह|nahi[n]?|nhi|mat|ki jagah|வேண்டாம்|வேணாம்|இல்லை|பதிலாக)(?!\w)"
)
_SCHEDULE_CORRECTION = re.compile(
    r"(?<!\w)(?:actually|बल्कि|उसकी जगह|uski jagah|"
    r"iske badle|அதற்குப் பதிலாக|அதற்கு பதிலாக)(?!\w)"
    r"|(?<!\w)(?:nahi[n]?|nhi|mat bhejo|नहीं|नही|मत भेजो|வேண்டாம்|வேணாம்)\s*[,;]\s*"
)
_MOVE_SCHEDULE = re.compile(
    r"\b(?:move|change|shift|switch|reschedule)\b.+?\s+to\s+(?=\w)"
)
WEEKDAYS = (
    ("monday", "सोमवार", "somvar", "திங்கள்"),
    ("tuesday", "मंगलवार", "mangalvar", "செவ்வாய்"),
    ("wednesday", "बुधवार", "budhvar", "புதன்"),
    ("thursday", "गुरुवार", "guruvar", "வியாழன்"),
    ("friday", "शुक्रवार", "shukravar", "வெள்ளி"),
    ("saturday", "शनिवार", "shanivar", "சனி"),
    ("sunday", "रविवार", "ravivar", "ஞாயிறு", "ஞாயிற்றுக்கிழமை"),
)
TERMINAL = {"resolved", "ops", "abuse_closed", "opted_out"}
YES = {"yes", "yes correct", "correct", "confirm", "confirmed", "yes please", "yes confirm",
       "ok", "okay", "हाँ", "हां", "हाँ सही है", "हां सही है", "जी हाँ", "haan", "haan sahi hai",
       "haan theek hai", "haan thik hai", "haan chalega", "han chalega", "हाँ चलेगा", "हां चलेगा",
       "हाँ ठीक है", "हां ठीक है", "ஆம்", "ஆம் சரி", "சரி"}
NO = {"no", "nope", "no thanks", "नहीं", "नहीं जी", "nahi", "nahin", "இல்லை", "வேண்டாம்"}


def answer(text: str) -> str:
    return " ".join(re.sub(r"[,!?.।]+", " ", normalized(text)).split())


# Match the whole instruction so a negation, condition, or correction cannot
# authorize a pending write just because the message begins with "yes".
_RETURN = (r"(?:cancel|wapas) (?:kar ?do|karo)|wapas (?:le jao|bhej ?do)|mat bhejo|"
           r"(?:कैंसिल|वापस) (?:कर दो|करो)|"
           r"(?:cancel|return) (?:it|this|the (?:parcel|order)|order)(?: please)?")


def return_instruction(text: str) -> bool:
    words = answer(text)
    return bool(re.fullmatch(_RETURN, words) or any(
        words.startswith(yes + " ") and re.fullmatch(_RETURN, words[len(yes) + 1:])
        for yes in YES
    ))


def return_without_discount(text: str) -> bool:
    condition = (r"(?:(?:nhi|nahi|nahin|no|नहीं) )?"
                 r"(?:(?:agar )?discount (?:nhi|nahi|nahin)(?: hai)? (?:toh?|then)|"
                 r"(?:अगर )?(?:discount|डिस्काउंट|छूट) नहीं(?: है)? तो|"
                 r"if (?:there is |there's )?no discount(?: then)?)")
    return bool(re.fullmatch(rf"{condition} (?:{_RETURN})", answer(text)))


_HINDI = re.compile(r"[\u0904-\u0939\u0958-\u0961]")
_TAMIL = re.compile(r"[\u0b85-\u0bb9]|\b(?:venum|vendum|vendam|naalaikku|naalai|eppo|anuppunga|pannunga|maathunga|enakku)\b")
_HINGLISH = re.compile(
    r"\b(?:aaj|kal|parso[n]?|raat|haan|nahi[n]?|chahiye|wapas|bhej(?:o|na)?|karo|kar do|"
    r"mera|meri|mere|mujhe|ke paas|hai|theek hai|band karo|bewakoof|bakwa{1,2}s|bekaar|pagal|chh(?:oo|u)t)\b"
)
_ENGLISH = re.compile(r"\b(?:i|you|my|your|give me|change the|change this|need to|can we|send it|come back)\b")
_HINGLISH_SCHEDULE = {variants[2] for variants in (*SLOTS.values(), *WEEKDAYS)}


def local_language(text: str, *, is_schedule: bool = False) -> str | None:
    """Recognize language cues on local turns without treating address labels as prose."""
    text = normalized(text)
    if _TAMIL.search(text):
        return "ta"
    if _HINDI.search(text):
        return "hi"
    if _HINGLISH.search(text) or (is_schedule and _HINGLISH_SCHEDULE.intersection(answer(text).split())):
        return "hinglish"
    assent = answer(text)
    if (assent in (YES | NO) - {"ok", "okay"} or _ENGLISH.search(text)
            or (is_schedule and re.search(r"[a-z]", text))):
        return "en"
    return None


def edge_intent(text: str) -> str | None:
    text = normalized(text)
    if re.search(r"\b(idiots?|useless|stupid|morons?|bewakoof|bakwa{1,2}s|bekaar|pagal|go to hell)\b"
                 r"|बेवकूफ|बेकार|मूर्ख|பயனற்ற|முட்டாள்", text):
        return "abuse"
    if re.search(r"\b(?:no\s+(?:discounts?|refunds?|free delivery)\s+(?:needed|required)|"
                 r"without\s+(?:any\s+)?(?:discounts?|refunds?))\b", text):
        return None
    if re.search(r"\b(discounts?|refunds?|free delivery|chhoot|chhut)\b|छूट|रिफंड|मुफ़्त|मुफ्त|தள்ளுபடி|இலவச|பணத்தைத் திருப்பி", text):
        return "policy"
    return None


def valid_schedule(day: str | None, slot: str | None, today: date) -> bool:
    try:
        wanted = date.fromisoformat(day or "")
    except ValueError:
        return False
    return 0 <= (wanted - today).days <= 3 and wanted.weekday() != 6 and slot in SLOTS


def schedule_only(text: str) -> bool:
    """Allow the local fast path only for an unambiguous date/slot answer."""
    words = r"day after tomorrow|tomorrow|today|parso[n]?|kal|aaj|परसों|कल|आज|நாளைமறுநாள்|நாளைக்கு|நாளை|இன்று"
    words += "|" + "|".join(word for variants in WEEKDAYS for word in variants)
    day = rf"(?:{words}|[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})"
    slot = "(?:" + "|".join(_SLOT_WORDS) + ")"
    correction = rf"(?:{day}\s+)?{slot}\s+(?:nahi[n]?|nhi|नहीं|नही|வேண்டாம்|வேணாம்)\s*[,;]\s*"
    return bool(re.fullmatch(rf"(?:{correction})?{day}?\s*{slot}?[.!।]?", normalized(text)))


_RELATIVE_DAYS = {
    word: offset for offset, words in enumerate((
        ("today", "aaj", "आज", "இன்று"),
        ("tomorrow", "kal", "कल", "நாளை", "நாளைக்கு"),
        ("day after tomorrow", "parso", "parson", "परसों", "நாளை மறுநாள்", "நாளைமறுநாள்"),
    )) for word in words
}
_WEEKDAY_NUMBERS = {word: idx for idx, variants in enumerate(WEEKDAYS) for word in variants}
_DATE_MENTION = re.compile(
    r"(?<!\w)(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|"
    + "|".join(sorted((*_RELATIVE_DAYS, *_WEEKDAY_NUMBERS), key=len, reverse=True)) + r")(?!\w)"
)
_REJECTS_NEXT_DAY = re.compile(
    r"(?<!\w)(?:not|never|don't|dont|cannot|can't|instead of|rather than)"
    r"(?:\s+(?:come|deliver|make it|on|do|schedule|send|it)){0,3}\s+$"
)
_REJECTS_PREVIOUS_DAY = re.compile(
    r"^\s*(?:doesn['’]t work|won['’]t work|is no good|nahi[n]?|nhi|नहीं|வேண்டாம்)(?!\w)"
)


def _schedule_date(text: str, today: date) -> str | None:
    candidates = set()
    rejected = False
    for mention in _DATE_MENTION.finditer(text):
        if (_REJECTS_NEXT_DAY.search(text[:mention.start()].replace("’", "'"))
                or _REJECTS_PREVIOUS_DAY.match(text[mention.end():])):
            rejected = True
            continue
        word = mention[0]
        if word in _RELATIVE_DAYS:
            offset = _RELATIVE_DAYS[word]
        elif word in _WEEKDAY_NUMBERS:
            offset = (_WEEKDAY_NUMBERS[word] - today.weekday()) % 7 or 7
        else:
            candidates.add(word)
            continue
        candidates.add((today + timedelta(days=offset)).isoformat())
    if len(candidates) == 1:
        return candidates.pop()
    # An explicit rejection or conflict must also invalidate any previously proposed date.
    return "invalid" if candidates or rejected else None


def local_schedule(text: str, today: date) -> dict:
    original = normalized(text)
    correction = _SCHEDULE_CORRECTION.split(original)[-1]
    if move := _MOVE_SCHEDULE.search(correction):
        correction = correction[move.end():]
    day = _schedule_date(correction, today)
    if not day and not _SLOT_MENTION.search(correction):
        correction = original
    result = {}
    if day := day or _schedule_date(original, today):
        result["date"] = day
    slots = set()
    rejected = False
    for mention in _SLOT_MENTION.finditer(correction):
        before, after = correction[:mention.start()], correction[mention.end():]
        word = mention["slot"]
        if word == "morning" and before.endswith("good "):
            continue
        # A rejected delivery date can carry its own slot ("don't come tomorrow morning").
        clause = re.split(r"[,;.!?।]|\bbut\b", before)[-1]
        if (_schedule_date(clause, today) == "invalid" or
                _REJECTS_NEXT_SLOT.search(before) or _REJECTS_PREVIOUS_SLOT.match(after)):
            rejected = True
        else:
            slots.add(_SLOT_WORDS[word])
    if slots or rejected:
        # Ambiguity or a rejection without a replacement invalidates any earlier slot.
        result["slot"] = next(iter(slots)) if len(slots) == 1 else "invalid"
    return result


_UNIT = r"(?:[A-Z]{1,3}[-/ ])?\d{1,5}[A-Za-z]?(?:[-/]\d+[A-Za-z]?)?(?!\w)"
# A numbered sector or road in the middle of a sentence is not a house number.
_HOUSE = re.compile(
    rf"(?<!\w)(?:house|flat|plot|door|unit|h\.?\s*no\.?|मकान|फ़्लैट|வீடு)\s*"
    rf"(?:no\.?\s*)?[#:]?\s*{_UNIT}|(?:^|(?<=[,.;।]))\s*{_UNIT}", re.I)
_PIN = re.compile(r"(?<!\w)(?:pin(?:\s?code)?|पिनकोड|पिन कोड|பின்கோடு)\s*[:=-]?\s*([0-9][\w/-]*)", re.I)
_LANDMARK = re.compile(r"(?:\b(?:near|opposite|beside|landmark)\b\s*[:=-]?\s*([^,;]+)|"
                       r"([^,;]+?)\s+(?:ke paas|के पास|அருகில்))", re.I)
_CITY = re.compile(r"(?:^|[,;]\s*)city\s*[:=-]\s*([^,;]+)", re.I)
_TRAILING_CITY = re.compile(r",\s*([A-Za-z]{3,}(?:[ ]+[A-Za-z]{3,})?)\s+(?=[0-9]{6}\b)")
_NON_CITY_WORDS = frozenset({
    "pin", "pincode", "code", "near", "landmark", "opposite", "beside",
    "sector", "phase", "block", "road", "lane", "street", "nagar", "colony",
    "extension", "ext", "apartment", "apartments", "apt", "enclave", "vihar", "park", "garden",
})
_ADDRESS_INTRO = re.compile(
    r"\b(?:(?:my|new|updated|correct)\s+)?address\s*(?:[:=]|is\s+(?:wrong|incorrect)\s*[.;]\s*it\s+is\b"
    r"|is\s+(?!(?:wrong|incorrect|galat|fine|ok|okay|correct|same|good)\b))",
    re.I,
)


def address_clue(text: str) -> bool:
    if _PIN.search(text) or (_HOUSE.search(text) and _LANDMARK.search(text)):
        return True
    if re.search(r"\b(?:address|flat|house|plot|pincode|landmark)\b|पता|முகவரி", text, re.I):
        if re.search(r"\b(?:is\s+(?:fine|ok|okay|correct|same|good)|don'?t\s+change|no\s+change)\b", text, re.I):
            return False
        return True
    return False


def address_fields(text: str, missing: str | None) -> dict:
    """Keep PII local. Extract supplied fields only, preserving partial corrections."""
    if missing == "pincode" and re.fullmatch(r"[0-9][\w/-]*", text.strip()):
        return {"pincode": text.strip()}
    fields = {}
    if trailing := _TRAILING_CITY.search(text):
        candidate = trailing[1].strip()
        if not set(candidate.casefold().split()).intersection(_NON_CITY_WORDS):
            fields["city"] = candidate
            text = text[:trailing.start()] + " " + text[trailing.end():]
    pin = _PIN.search(text) or re.search(r"(?<!\w)([0-9]{5,}[\w/-]*)(?!\w)", text)
    if pin:
        fields["pincode"] = pin[1]
        text = text[:pin.start()] + text[pin.end():]
    text = strip_contact_pii(text)
    city = _CITY.search(text)
    if city:
        fields["city"] = city[1].strip()
        text = text[:city.start()] + text[city.end():]
    landmark = _LANDMARK.search(text)
    if landmark:
        fields["landmark"] = (landmark[1] or landmark[2]).strip(" .,।")
        text = text[:landmark.start()] + text[landmark.end():]
    if intro := _ADDRESS_INTRO.search(text):
        text = text[intro.end():].lstrip()
    house = _HOUSE.search(text)
    if house:
        cleaned = re.sub(r"\s*,\s*(?:,\s*)+", ", ", text[house.start():])
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.;।")
        if cleaned:
            fields["line1"] = cleaned
    if not fields and missing in ("city", "landmark") and text.strip():
        fields[missing] = text.strip()
    return fields


def missing_address(draft: dict) -> str | None:
    if not re.fullmatch(r"[0-9]{6}", draft.get("pincode", "")):
        return "pincode"
    if not _HOUSE.match(draft.get("line1", "")):
        return "line1"
    for field in ("landmark", "city"):
        if not draft.get(field, "").strip():
            return field
    return None


def summary(draft: dict, language: str) -> str:
    if draft["action"] == "address":
        return ", ".join(draft[key] for key in ("line1", "landmark", "city", "pincode"))
    if draft["action"] == "reattempt":
        return f"{draft['date']} ({localized(SLOTS[draft['slot']], language)})"
    return ""
