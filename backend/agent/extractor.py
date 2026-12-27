"""Small typed boundary around the model. It has no TMS tools or customer identifiers."""

import asyncio
import json
import random
from dataclasses import dataclass
from datetime import date
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agent.brand_policy import BrandPolicy, Language
from backend.agent.prompts import LANGUAGES, SYSTEM_PROMPT
from backend.config import Settings
from backend.safety.pii import mask_pii


Intent = Literal["reattempt", "address_update", "prepaid", "rto", "abuse", "policy", "off_topic", "clarify"]


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Intent = Field(description="The requested outcome. Choose an identifiable intent even if details are missing.")
    language: Language | None = Field(description="Language of the latest customer turn, or null if ambiguous.")
    date: str | None = Field(description="Requested re-attempt date in YYYY-MM-DD format, or null when absent.")
    slot: Literal["morning", "afternoon", "evening", "invalid"] | None = Field(
        description="Requested re-attempt slot, invalid if explicitly unsupported, or null when absent.")


class Usage(BaseModel):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)


@dataclass(frozen=True)
class Result:
    fields: Extraction | None
    usage: Usage
    issue: Literal["incomplete", "refused", "invalid_response"] | None = None


class Extractor:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def extract(self, text: str, language: str, today: date, pending: str | None,
                      *, brand: BrandPolicy | None = None) -> Result:
        key = self.settings.openai_api_key.get_secret_value()
        if not key:
            raise ValueError("Missing extraction credentials")
        pending_intents = {
            "address": "address_update",
            "reattempt": "reattempt",
            "prepaid": "prepaid",
            "rto": "rto",
        }
        context = {
            "language": language if language in LANGUAGES else "en",
            "today_ist": today.isoformat(),
            "pending_action": pending_intents.get(pending),
            "text": mask_pii(text),
        }
        prompt = SYSTEM_PROMPT
        if brand is not None:
            prompt += (
                "\nBrand context follows. Classify the customer's actual request even when "
                "the requested action is unavailable. The application enforces the allowed actions.\n"
                + brand.model_dump_json()
            )
        payload = {
            "model": self.settings.extraction_model, "temperature": 0,
            "max_completion_tokens": 120, "store": False,
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "delivery_intent", "strict": True, "schema": Extraction.model_json_schema(),
            }},
        }
        async with httpx.AsyncClient(timeout=15) as client:
            for attempt in range(3):
                try:
                    response = await client.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {key}"},
                        json=payload,
                    )
                except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError):
                    if attempt == 2:
                        raise
                    delay = 0.3 * 2**attempt
                    await asyncio.sleep(delay + random.uniform(0, delay / 2))
                    continue
                if response.status_code != 429 and not 500 <= response.status_code < 600:
                    response.raise_for_status()
                    body = response.json()
                    break
                if attempt == 2:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After", "")
                delay = min(float(retry_after), 5.0) if retry_after.isascii() and retry_after.isdecimal() else 0.3 * 2**attempt
                await asyncio.sleep(delay + random.uniform(0, delay / 2))
            else:
                raise AssertionError("extraction retry loop exhausted")
        usage = Usage.model_validate(body["usage"])
        try:
            choice = body["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict):
                return Result(None, usage, "invalid_response")
            if message.get("refusal"):
                return Result(None, usage, "refused")
            if choice["finish_reason"] != "stop":
                return Result(None, usage, "incomplete")
            return Result(Extraction.model_validate_json(message["content"]), usage)
        except (IndexError, KeyError, TypeError, ValidationError):
            return Result(None, usage, "invalid_response")
