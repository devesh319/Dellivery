from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./dellivery.db"
    tms_base_url: str = ""
    tms_api_key: SecretStr = SecretStr("")
    ops_access_key: SecretStr = SecretStr("")
    enable_eval_hooks: bool = False
    enable_ndr_worker: bool = False
    ndr_poll_interval_seconds: float = Field(default=120, gt=0)
    no_reply_reminder_seconds: int = Field(default=900, gt=0)
    no_reply_handoff_seconds: int = Field(default=900, gt=0)

    openai_api_key: SecretStr = SecretStr("")
    extraction_model: str = "gpt-4o-mini"
    # Pilot estimates in INR per million tokens. Set both when changing model.
    input_inr_per_million: float = Field(default=13, ge=0)
    output_inr_per_million: float = Field(default=52, ge=0)
