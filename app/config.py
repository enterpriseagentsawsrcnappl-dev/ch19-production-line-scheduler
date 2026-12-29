"""Runtime settings, read from environment variables (12-factor)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SCHED_", extra="ignore")

    database_url: str | None = None          # None: in-memory store (tests, local demo)
    model_provider: str = "offline"          # "offline" or "bedrock" (scheduler reasoning for conflict summaries)
    bedrock_model_id: str = "anthropic.claude-3-5-haiku-20241022-v1:0"
    aws_region: str = "us-east-1"
    horizon_slots: int = 48                  # slots the scheduler looks ahead
    max_attempts: int = 5                    # PRD FR2: a failed claim retries with a new proposal, then escalates
    lease_seconds: int = 60                  # a claim expires unless renewed, so a crashed agent cannot hold it


@lru_cache
def get_settings() -> Settings:
    return Settings()
