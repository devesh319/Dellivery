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
    r"|\bno more (?:messages|texts)\b|\bstop bhejna\b"
    r"|(?:message|msg) mat bhejna|(?:मैसेज|संदेश) (?:न करें|मत करना)"
    r"|(?:मैसेज|संदेश|मेसेज)\s+(?:भेजना बंद|मत भेज|न भेज|बंद)"
    r"|(?:செய்தி|செய்திகள்|மெசேஜ்)\s+(?:அனுப்பாத|அனுப்ப வேண்டாம்|வேண்டாம்)"
)


def is_opt_out(text: str) -> bool:
    text = normalized(text).replace("’", "'")
    # Keep negated commands distinct from explicit withdrawal of consent.
    text = re.sub(r"\b(?:don't|dont|do not|never)\s+(?:stop|unsubscribe|opt[ -]?out)\b", "", text)
    return bool(_OPT_OUT.search(text))


_PHONE = re.compile(
    r"(?<![\d+])(?:\+91[ \t-]?\d{10}|\+?\d{10,}"
    r"|(?:\+91[ \t-]?)?(?:\(\d{5}\)|\d{5})[ \t-]+\d{5}"
    r"|(?:\+\d{1,3}[ \t-]?)?(?:\(\d{3}\)|\d{3})[ \t.-]+\d{3}[ \t.-]+\d{4})(?!\d)"
)
_EMAIL = re.compile(
    r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+",
)
_NAME = re.compile(
    r"(?<!\w)(?:my\s+name\s+is|mera\s+naam|मेरा\s+नाम|என்\s+பெயர்)"
    r"(?:[ \t]*[:=][ \t]*|[ \t]+)(?![ \t])"
    r"((?:(?:Mr|Mrs|Ms|Dr)\.[ \t]+)?[^,.:!?।;\r\n\[\]]+?)"
    r"(?=[ \t]*(?:[,.:!?।;\r\n\[\]]|$))",
    re.IGNORECASE,
)
_UNIT = r"(?:[a-z]{1,3}[-/])?\d{1,5}[a-z]?(?:[-/]\d+[a-z]?)*(?![\w/-])"
_STREET = (
    r"(?:[\w’'-]+[ \t]+){0,5}"
    r"(?:street|road|lane|avenue|drive|boulevard|marg|gali|apartments?|colony)\b"
)
_ADDRESS = re.compile(
    rf"(?<!\w)(?:(?:flat|house|plot|door|unit|h\.?[ \t]*no\.?|मकान|फ़्लैट|வீட்டு[ \t]+எண்)"
    rf"[ \t]*(?:number|no\.?)?[ \t]*[#:]?[ \t]*(?:[a-z] )?{_UNIT}"
    rf"(?:(?:[ \t]*,[ \t]*|[ \t]+){_STREET})?"
    rf"|(?<![-/])\d{{1,5}}[a-z]?[ \t]+"
    rf"(?!(?:[ap]\.?m\.?|days?|hours?|minutes?|weeks?)\b){_STREET})",
    re.IGNORECASE,
)


def mask_pii(text: str, *, private_values: tuple[str, ...] = ()) -> str:
    """Replace PII spans while preserving surrounding text and formatting."""
    spans = [match.span() for pattern in (_PHONE, _EMAIL, _ADDRESS) for match in pattern.finditer(text)]
    spans.extend(match.span(1) for match in _NAME.finditer(text))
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
