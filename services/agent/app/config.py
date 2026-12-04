from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    """Read from environment variables once, at startup.

    Every number has bounds, so a typo in .env fails at startup with a clear
    message instead of misbehaving later (JPL rule 5: check your inputs).
    """

    model_config = SettingsConfigDict(hide_input_in_errors=True)

    llm_provider: Literal["anthropic", "gemini", "fake"] = "anthropic"
    anthropic_model: str = Field(default="claude-opus-5-5", min_length=1)
    gemini_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    gemini_model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^gemini-[a-z0-9.-]+$")
    gemini_max_output_tokens: int = Field(default=8192, gt=0, le=65_536)
    # How hard Claude works. Code review rewards care, so we default to "high".
    review_effort: Effort = "high"
    review_max_tokens: int = Field(default=32_000, gt=0, le=128_000)
    # ~4 characters per token, so this caps one review at roughly 50k input tokens.
    max_diff_chars: int = Field(default=200_000, gt=0, le=1_000_000)
    # Related code the GitHub integration sends along: about 15k tokens at most.
    max_context_chars: int = Field(default=60_000, gt=0, le=500_000)
    # Hard deadline for one review, so no stream can run (and bill) forever.
    review_timeout_seconds: float = Field(default=600, gt=0, le=3600)
    # Send an SSE comment this often so proxies don't drop a quiet connection.
    keepalive_seconds: float = Field(default=15, gt=0, le=60)
    fake_delay_seconds: float = Field(default=0.05, ge=0, le=5)

    @model_validator(mode="after")
    def require_gemini_key(self) -> Self:
        if self.llm_provider == "gemini":
            key = self.gemini_api_key.get_secret_value()
            if not key or not key.isascii() or any(character.isspace() for character in key):
                raise ValueError("Set GEMINI_API_KEY to a Google AI Studio API key")
        return self


settings = Settings()
