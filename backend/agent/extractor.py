"""Small typed boundary around the model. It has no TMS tools or customer identifiers."""

import json
from dataclasses import dataclass
from datetime import date
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agent.prompts import LANGUAGES, SYSTEM_PROMPT
from backend.config import Settings
from backend.safety.pii import mask_pii


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["reattempt", "address", "prepaid", "rto", "abuse", "policy", "off_topic", "clarify"]
    date: str | None
    slot: Literal["morning", "afternoon", "evening", "invalid"] | None


class Usage(BaseModel):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)


@dataclass(frozen=True)
class Result:
    fields: Extraction | None
    usage: Usage


class Extractor:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def extract(self, text: str, language: str, today: date, pending: str | None) -> Result:
        key = self.settings.openai_api_key.get_secret_value()
        if not key:
            raise ValueError("Missing extraction credentials")
        context = {
            "language": language if language in LANGUAGES else "en",
            "today_ist": today.isoformat(),
            "pending_action": pending if pending in ("reattempt", "address", "prepaid", "rto") else None,
            "text": mask_pii(text),
        }
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": self.settings.extraction_model, "temperature": 0,
                    "max_completion_tokens": 120, "store": False,
                    "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                                 {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
                    "response_format": {"type": "json_schema", "json_schema": {
                        "name": "delivery_intent", "strict": True, "schema": Extraction.model_json_schema(),
                    }},
                },
            )
            response.raise_for_status()
            body = response.json()
        usage = Usage.model_validate(body["usage"])
        try:
            choice = body["choices"][0]
            if choice["finish_reason"] != "stop" or choice["message"].get("refusal"):
                return Result(None, usage)
            fields = Extraction.model_validate_json(choice["message"]["content"])
        except (IndexError, KeyError, TypeError, ValidationError):
            fields = None
        return Result(fields, usage)
