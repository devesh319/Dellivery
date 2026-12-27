"""Redact known customer values and common PII patterns from free text."""

import logging
import re
import unicodedata


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


# Explicit contact opt-outs. "Stop wasting my time" is not a STOP command.
_OPT_OUT = re.compile(
    r"^(?:please\s+)?stop(?:\s+please)?[.!।,\s]*$|\b(?:unsubscribe|opt[ -]?out)\b"
    r"|\b(?:stop\s+(?:(?:all|these|delivery)\s+)?(?:messages?|texts?|messaging|texting|contacting)|stop sending (?:me )?(?:messages?|texts?)|(?:do not|don't|dont|never)\s+"
    r"(?:message|text|contact)|(?:do not|don't|dont) send (?:me )?(?:any )?(?:messages?|texts?)|(?:messages?|texts?)\s+(?:send\s+)?band\s+karo|bhejna\s+band\s+karo|"
    r"(?:message|msg)\s+mat\s+(?:bhejo|karo))\b"
    r"|\bstop\s+(?:reaching\s+out|getting\s+in\s+touch)(?:\s+to\s+me|\s+with\s+me)?\b"
    r"|\bno more (?:delivery )?(?:messages?|texts?|notifications?|updates?)\b(?!\s+(?:to|of)\s+(?:my|the)\s+(?:address|slot|order))"
    r"|\b(?:don't|do not) want (?:to receive )?(?:any )?(?:more|further) (?:delivery )?(?:messages?|texts?|notifications?|updates?)\b"
    r"|\b(?:please )?(?:do not|don't|dont|never) send (?:me )?(?:any )?(?:delivery )?(?:notifications?|updates?|messages?|texts?)\b"
    r"|\b(?:take|remove) my (?:number|phone number) (?:off|from) (?:your|the) (?:contact |mailing )?list\b"
    r"|\b(?:mujhe )?(?:aur |ab )?(?:messages?|msg|sms|notifications?|updates?) (?:nahi[n]?|nhi) chahiye\b"
    r"|\b(?:remove|take) me (?:off|from) (?:your|the) (?:mailing|contact|message|sms) list\b"
    r"|\b(?:don't|do not|never)\s+(?:reach out|get in touch)\b|\bstop bhejna\b"
    r"|\b(?:msg|messages?|sms|updates?|notifications?)\s+(?:bhejna\s+)?(?:mat\s+bhej\w*|band\s+(?:kar\s*do|karna|karo))\b"
    r"|\b(?:contact|sampark)\s+(?:mat\s+(?:karo|karna)|karna\s+band\s+karo)\b"
    r"|(?:message|msg) mat bhejna|(?:मैसेज|संदेश) (?:न करें|मत करना)"
    r"|(?:मैसेज|संदेश|मेसेज|सूचनाएँ|सूचनाएं|अपडेट)\s+(?:भेजना बंद|मत भेज|न भेज|बंद|नहीं चाहिए)"
    r"|(?:मुझसे\s+)?(?:संपर्क|सम्पर्क)\s+(?:मत\s+कर|न\s+कर|करना\s+बंद)"
    r"|(?:செய்தி(?:கள்|களை)?|மெசேஜ்|அறிவிப்பு(?:கள்|களை)?)\s+(?:அனுப்பாத|அனுப்ப\s+வேண்டாம்|வேண்டாம்|அனுப்புவதை\s+நிறுத்த)"
    r"|(?:என்னைத்?\s+)?தொடர்பு\s+(?:கொள்ள\s+வேண்டாம்|கொள்ளாத|கொள்வதை\s+நிறுத்த)"
    r"|\b(?:msg|message|sms)\s+(?:anuppa\s+vendam|anuppadhe(?:enga)?|panna\s+vendam)\b"
)


def is_opt_out(text: str) -> bool:
    text = normalized(text).replace("’", "'")
    # Keep negated commands distinct from explicit withdrawal of consent.
    text = re.sub(r"\b(?:don't|dont|do not|never)\s+(?:stop|unsubscribe|opt[ -]?out)\b", "", text)
    return bool(_OPT_OUT.search(text))


_PHONE = re.compile(
    r"(?<![\d+])(?:\+91[ \t-]?\d{10}|\+?\d{10,}"
    r"|(?:\+91[ \t-]?)?(?:\(\d{5}\)|\d{5})[ \t-]+\d{5}"
    r"|(?:\+\d{1,3}[ \t-]?)?(?:\(\d{3}\)|\d{3})[ \t.-]+\d{3}[ \t.-]+\d{4}"
    r"|(?<![\d+-])(?:\+91[ \t-]?)?(?!\d{4}-\d{2}-\d{2}\b)\d{4}[ \t.-]+\d{3}[ \t.-]+\d{3}"
    r"|(?<![\d+-])(?:\+91[ \t-]?)?\d{3}[ \t.-]+\d{4}[ \t.-]+\d{3}"
    r"|(?<![\d+-])(?:\+91[ \t-]?)?\d{2}(?:[ \t.-]+\d{2}){4})(?!\d)"
)
_EMAIL = re.compile(
    r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+",
)
_NAME = re.compile(
    r"(?<!\w)(?:my\s+name\s+is|(?:recipient|customer)(?:\s+name)?\s*(?=[:=])|"
    r"mera\s+naam|receiver\s+ka\s+naam|मेरा\s+नाम|प्राप्तकर्ता\s+का\s+नाम|"
    r"என்\s+பெயர்|பெறுநர்\s+பெயர்|en\s+peyar)"
    r"(?:[ \t]*[:=][ \t]*|[ \t]+)(?![ \t])"
    r"((?:(?:Mr|Mrs|Ms|Dr)\.[ \t]+)?[^,.:!?।;\r\n\[\]]+?)"
    r"(?=[ \t]*(?:[,.:!?।;\r\n\[\]]|\b(?:about|on|regarding|ko|ke\s+liye)\b|$))",
    re.IGNORECASE,
)
_CONTACT_NAME = re.compile(
    r"\b(?i:ask|text|contact|call)\s+([A-Z][a-z]+(?:[ '-][A-Z][a-z]+){0,3})\b"
)
_UNIT = r"(?:[a-z]{1,3}[-/])?\d{1,5}[a-z]?(?:[-/]\d+[a-z]?)*(?![\w/-])"
_STREET = (
    r"(?:[^\W\d][^\s,.;:!?।]*[ \t]+){0,5}"
    r"(?:street|road|lane|avenue|drive|boulevard|marg|gali|apartments?|colony|"
    r"सड़क|मार्ग|गली|कॉलोनी|தெரு|சாலை|நகர்)(?!\w)"
)
_ADDRESS = re.compile(
    rf"(?<!\w)(?:(?:flat|house|plot|door|unit|h\.?[ \t]*no\.?|मकान|फ़्लैट|फ्लैट|வீட்டு[ \t]+எண்|கதவு[ \t]+எண்)"
    rf"[ \t]*(?:number|no\.?)?[ \t]*[#:]?[ \t]*(?:[a-z] )?{_UNIT}"
    rf"(?:(?:[ \t]*,[ \t]*|[ \t]+){_STREET})?"
    rf"|(?<![-/])\d{{1,5}}[a-z]?[ \t]+"
    rf"(?!(?:[ap]\.?m\.?|days?|hours?|minutes?|weeks?)\b){_STREET})",
    re.IGNORECASE,
)
_LOCALITY = re.compile(
    r"\b(?:[A-Z][a-z]+ +){1,3}(?:Vihar|Nagar|Residency|Enclave)"
    r"(?:,? +(?:Building|Block|Tower) +[A-Za-z0-9-]+)?\b"
)
_LABELED_ADDRESS = re.compile(
    r"(?<!\w)(?:address|delivery address|pata|पता|முகவரி|mugavari)[ \t]*[:=][ \t]*"
    r"([^\s.!?।;\[\]][^.!?।;\r\n\[\]]*)",
    re.IGNORECASE,
)


_CONTACT_CHUNK = re.compile(
    rf"(?<!\w)(?:(?:call|contact|phone|tel|mob(?:ile)?|email|reach(?:\s+me)?)(?:\s+me)?(?:\s+(?:on|at))?\s*[:=-]?\s*)?(?:{_PHONE.pattern}|{_EMAIL.pattern})",
    re.IGNORECASE,
)


def strip_contact_pii(text: str) -> str:
    """Remove inline phone numbers and emails from structured address text."""
    return _CONTACT_CHUNK.sub("", text)


def mask_pii(text: str, *, private_values: tuple[str, ...] = ()) -> str:
    """Replace PII spans while preserving surrounding text and formatting."""
    spans = [match.span() for pattern in (_PHONE, _EMAIL, _ADDRESS, _LOCALITY) for match in pattern.finditer(text)]
    for pattern in (_NAME, _CONTACT_NAME, _LABELED_ADDRESS):
        spans.extend(match.span(1) for match in pattern.finditer(text))
    for private in private_values:
        parts = private.split()
        if parts:
            value = r"\s+".join(map(re.escape, parts))
            spans.extend(match.span() for match in re.finditer(rf"(?<!\w){value}(?!\w)", text, re.IGNORECASE))

    # Match on the original text so overlapping detectors can cover the full value.
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))

    chunks = []
    cursor = 0
    for start, end in merged:
        chunks.extend((text[cursor:start], "[REDACTED]"))
        cursor = end
    chunks.append(text[cursor:])
    return "".join(chunks)


def redact_tms_request_log(record: logging.LogRecord) -> bool:
    """httpx logs the full URL even when the HTTP response body is never logged."""
    if isinstance(record.args, tuple) and len(record.args) >= 2 and str(record.msg).startswith("HTTP Request:"):
        url = str(record.args[1])
        if "/v1/pincodes/" in url or "/v1/shipments/" in url or "awb=" in url:
            url = re.sub(r"(/v1/(?:pincodes|shipments)/)[^/?]+", r"\1[redacted]", url)
            url = re.sub(r"([?&]awb=)[^&]*", r"\1[redacted]", url)
            record.args = (record.args[0], url, *record.args[2:])
    return True
