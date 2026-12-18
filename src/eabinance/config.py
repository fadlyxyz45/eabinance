"""Strict configuration for the Binance USD-M Futures Demo environment."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEMO_BASE_URL = "https://demo-fapi.binance.com"


@dataclass(frozen=True, slots=True)
class Settings:
    api_key: str
    api_secret: str
    base_url: str = DEMO_BASE_URL
    timeout_seconds: float = 10.0
    recv_window_ms: int = 5_000

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        api_key = os.getenv("BINANCE_DEMO_API_KEY", "").strip()
        api_secret = os.getenv("BINANCE_DEMO_API_SECRET", "").strip()
        if not api_key or not api_secret:
            raise ValueError(
                "Missing BINANCE_DEMO_API_KEY or BINANCE_DEMO_API_SECRET. "
                "Set them in your local .env file; never paste them into chat."
            )
        return cls(api_key=api_key, api_secret=api_secret)
