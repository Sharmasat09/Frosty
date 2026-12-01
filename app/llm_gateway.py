# couple-backend/app/llm_gateway.py
import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 20
REQUEST_TIMEOUT = 15


@dataclass(frozen=True)
class ModelSlot:
    provider: str
    model: str
    key_index: int
    api_key: str
    base_url: str | None = None

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def cache_id(self) -> tuple[str, str, int]:
        return (self.provider, self.model, self.key_index)


def _split_env(var_name: str, fallback_var: str | None = None, default: str = "") -> list[str]:
    raw = os.getenv(var_name) or (os.getenv(fallback_var, "") if fallback_var else "") or default
    return [item.strip() for item in raw.split(",") if item.strip()]


def build_gateway_slots() -> list[ModelSlot]:
    """Build ordered fallback slots: fastest provider first, models-first per key."""
    slots: list[ModelSlot] = []

    # Ordered fastest -> broadest fallback
    provider_configs = [
        (
            "cerebras",
            _split_env("CEREBRAS_API_KEYS", "CEREBRAS_API_KEY"),
            _split_env("CEREBRAS_MODELS", default="gpt-oss-120b"),
            "https://api.cerebras.ai/v1",
        ),
        (
            "groq",
            _split_env("GROQ_API_KEYS", "GROQ_API_KEY"),
            _split_env(
                "GROQ_MODELS",
                "FROSTY_MODELS",
                default="openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b",
            ),
            None,
        ),
        (
            "gemini",
            _split_env("GEMINI_API_KEYS", "GEMINI_API_KEY"),
            _split_env("GEMINI_MODELS", default="gemini-2.5-flash,gemini-2.5-flash-lite"),
            None,
        ),
        (
            "openrouter",
            _split_env("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"),
            _split_env("OPENROUTER_MODELS", default="openrouter/free"),
            "https://openrouter.ai/api/v1",
        ),
    ]

    for provider, keys, models, base_url in provider_configs:
        for key_idx, api_key in enumerate(keys):
            for model in models:
                slots.append(
                    ModelSlot(
                        provider=provider,
                        model=model,
                        key_index=key_idx,
                        api_key=api_key,
                        base_url=base_url,
                    )
                )
    return slots


class LLMGateway:
    def __init__(self) -> None:
        self.slots: list[ModelSlot] = build_gateway_slots()
        self._cooldown_until: dict[tuple[str, str, int], float] = {}
        self._llm_cache: dict[tuple[str, str, int], BaseChatModel] = {}

    def get_ordered_slots(self) -> list[ModelSlot]:
        if not self.slots:
            raise RuntimeError("No LLM provider API keys configured in .env")
        now = time.monotonic()
        healthy = [s for s in self.slots if self._cooldown_until.get(s.cache_id, 0) <= now]
        return healthy if healthy else self.slots

    def get_llm(self, slot: ModelSlot) -> BaseChatModel:
        if slot.cache_id not in self._llm_cache:
            if slot.provider == "groq":
                llm: BaseChatModel = ChatGroq(
                    model=slot.model,
                    api_key=SecretStr(slot.api_key),
                    max_retries=0,
                    timeout=REQUEST_TIMEOUT,
                )
            elif slot.provider == "gemini":
                llm = ChatGoogleGenerativeAI(
                    model=slot.model,
                    google_api_key=slot.api_key,
                    max_retries=0,
                    timeout=REQUEST_TIMEOUT,
                )
            else:
                # OpenAI-compatible providers (Cerebras, OpenRouter)
                llm = ChatOpenAI(
                    model=slot.model,
                    api_key=SecretStr(slot.api_key),
                    base_url=slot.base_url,
                    max_retries=0,
                    timeout=REQUEST_TIMEOUT,
                )
            self._llm_cache[slot.cache_id] = llm
        return self._llm_cache[slot.cache_id]

    def mark_failed(self, slot: ModelSlot, error: Exception) -> None:
        self._cooldown_until[slot.cache_id] = time.monotonic() + COOLDOWN_SECONDS
        logger.warning(
            "LLM Gateway: %s (key #%d) failed (%s). Cooling down %ds...",
            slot.label,
            slot.key_index + 1,
            error,
            COOLDOWN_SECONDS,
        )

    def status(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return [
            {
                "provider": s.provider,
                "model": s.model,
                "key_slot": s.key_index + 1,
                "healthy": self._cooldown_until.get(s.cache_id, 0) <= now,
            }
            for s in self.slots
        ]


gateway = LLMGateway()