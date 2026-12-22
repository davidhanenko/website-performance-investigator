from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    effort: str = "medium"
    model: str = "anthropic:claude-sonnet-5-5"
    naming_model: str = "anthropic:claude-haiku-5-5"
    naming_effort: str = "low"
    psi_api_key: str | None = None
    # longest one model call waits for its answer before the client retries it (twice)
    model_timeout_s: float = Field(120, gt=0)

    # longest one Chrome load may take before it counts as failed
    load_limit_s: int = 180
    # longest navigate_page waits for the page to load (the tool's own default)
    nav_timeout_s: int = 100
    baseline_loads: int = 3  # 3 for testing , 5 for production
    # the investigator's limits: when one is hit the loop ends and the run is cut short
    max_tests: int = 8
    max_minutes: int = 90
    # INP: how many controls are clicked, each once on a fresh load
    max_interactions: int = 5
    # every run's graph state, one thread per run folder
    checkpoint_db: Path = Path("runs/checkpoints.sqlite")


settings = Settings()
