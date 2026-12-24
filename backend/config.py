from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./dellivery.db"
    tms_base_url: str = ""
    tms_api_key: SecretStr = SecretStr("")
    enable_eval_hooks: bool = False
