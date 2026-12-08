from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    effort: str = "medium"
    model: str = "anthropic:claude-sonnet-5-5"
    psi_api_key: str | None = None


settings = Settings()
