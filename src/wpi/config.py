from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str | None = None
    model: str = "anthropic:claude-sonnet-5-5"
    psi_api_key: str | None = None


settings = Settings()
