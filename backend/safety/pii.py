"""Fail-closed text projection for the model and conversation transcripts."""

import logging
import re
import unicodedata


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


# Explicit contact opt-outs. "Stop wasting my time" is not a STOP command.
_OPT_OUT = re.compile(
    r"^(?:please\s+)?stop(?:\s+please)?[.!।,\s]*$|\b(?:unsubscribe|opt[ -]?out)\b"
    r"|\b(?:stop\s+(?:(?:all|these|delivery)\s+)?(?:messages?|texts?|messaging|texting|contacting)|stop sending (?:me )?(?:messages?|texts?)|(?:do not|don't|dont|never)\s+"
    r"(?:message|text|contact)|(?:do not|don't|dont) send (?:me )?(?:any )?(?:messages?|texts?)|(?:messages?|texts?)\s+band\s+karo|bhejna\s+band\s+karo|"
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


# Only public delivery vocabulary can cross the trust boundary. Unknown names,
# unlabelled address fragments and arbitrary numeric identifiers all collapse.
# Dates, address fields and pincode corrections are processed on-device.
_VOCABULARY = set("""
i we it this my the a to at in on is can could would like want need have ready
please delivery deliver redeliver reattempt retry reschedule again available home
today tomorrow day after days later morning afternoon evening night monday tuesday
wednesday thursday friday saturday sunday next week any time between before
one two three four not never no ordered order refuse refused cancel return parcel
package cod cash online pay payment prepaid upi link collect change update wrong address
flat house landmark pincode city near yes correct confirm sorry instead but only if
discount refund free useless idiot idiots stupid wasting match cricket weather
main mujhe mera meri ghar pe par nahi tha thi kal parso parson aaj subah dopahar
shaam sham raat theek thik hai hain karo kar do dena bhejo fir phir chahiye nahi
kiya mangaya order wapas paisa paise nahi cash online sakta sakti hu hoon galat
pata ke paas sahi haan ji match kaun jeeta discount do tabhi lunga hai
आज कल परसों सुबह दोपहर शाम रात रविवार सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार
मैं घर पर नहीं था थी फिर से डिलीवरी भेजें भेज दो चाहिए नकद क्या ऑनलाइन भुगतान कर सकता हूँ
ऑर्डर किया मंगाया ही वापस रद्द हाँ सही है पिनकोड पता गलत छूट रिफंड मुफ्त मैच कौन जीता
இன்று நாளை நாளைக்கு நாளைமறுநாள் மறுநாள் காலை மதியம் மாலை இரவு ஞாயிறு
வீட்டில் இல்லை மீண்டும் அனுப்புங்கள் வேண்டும் சரி ஆம் வேண்டாம் பணம் கையில் இல்லை
ஆன்லைனில் செலுத்த முடியுமா பணம் கட்டுகிறேன் ஆர்டர் செய்யவில்லை திருப்பி அனுப்பவும்
முகவரி தவறு அருகில் பின்கோடு தள்ளுபடி கொடுத்தால் வாங்குகிறேன் பயனற்றவர்கள்
தொல்லை செய்யாதீர்கள் போட்டியில் யார் வென்றது
""".split())


def mask_pii(text: str, *, private_values: tuple[str, ...] = ()) -> str:
    """Return safe intent cues only. No raw free-text fallback is permitted."""
    text = normalized(text)
    for private in sorted(filter(None, private_values), key=len, reverse=True):
        text = text.replace(normalized(private), " [redacted] ")
    text = re.sub(r"(?:\bmy name is|\bmera naam|मेरा नाम|என் பெயர்)\s+[^,.!?।;]+",
                  " [redacted] ", text)
    text = re.sub(r"(?:\b(?:flat|house|plot|door)\s*(?:no\.?\s*)?[#:]?\s*"
                  r"(?:[a-z]{1,3}[-/ ])?[0-9])[^.!?।;]*", " address [redacted] ", text)
    text = text.replace("don't", "do not").replace("can't", "can not")
    # Include combining marks in each token (Hindi and Tamil).
    words = "".join(ch if unicodedata.category(ch)[0] in "LM" else " " for ch in text)
    safe = []
    for word in words.split():
        token = word if word in _VOCABULARY else "[redacted]"
        if token != "[redacted]" or not safe or safe[-1] != token:
            safe.append(token)
    return " ".join(safe) or "[redacted]"


def redact_tms_request_log(record: logging.LogRecord) -> bool:
    """httpx logs the full URL even when the HTTP response body is never logged."""
    if isinstance(record.args, tuple) and len(record.args) >= 2 and str(record.msg).startswith("HTTP Request:"):
        url = str(record.args[1])
        if "/v1/pincodes/" in url or "/v1/shipments/" in url or "awb=" in url:
            url = re.sub(r"(/v1/(?:pincodes|shipments)/)[^/?]+", r"\1[redacted]", url)
            url = re.sub(r"([?&]awb=)[^&]*", r"\1[redacted]", url)
            record.args = (record.args[0], url, *record.args[2:])
    return True
