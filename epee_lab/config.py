from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
DB_PATH = Path(os.environ.get("EPEE_DB", DATA_DIR / "epee.db"))
LOG_DIR = ROOT / "logs"
EXPORT_DIR = DATA_DIR / "exports"

HOST = os.environ.get("EPEE_HOST", "127.0.0.1")
PORT = int(os.environ.get("EPEE_PORT", "8840"))   # 8765 / 8787 are used by other services — never reuse
SECRET_KEY = os.environ.get("EPEE_SECRET_KEY", "")

YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
MONID_API_KEY = os.environ.get("MONID_API_KEY", "")   # monid.ai free YouTube transcripts (lessons)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# Models — override in .env without code changes
GEMINI_VIDEO_MODEL = os.environ.get("GEMINI_VIDEO_MODEL", "gemini-2.5-flash")
GEMINI_TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-2.5-flash-lite")
# Model pools (tried in order; each model has its own free-tier daily quota).
# Matches keep the strongest model for accuracy; lessons/tactics summaries use lite models.
GEMINI_POOL_MATCH = [m for m in os.environ.get("GEMINI_POOL_MATCH", GEMINI_VIDEO_MODEL).split(",") if m]
GEMINI_POOL_LESSON = [m for m in os.environ.get("GEMINI_POOL_LESSON", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m]

# USD per 1M tokens (input, output). Check https://ai.google.dev/pricing and override in .env
# as PRICE_<MODEL with dashes/dots replaced by _>=in,out  e.g. PRICE_GEMINI_2_5_FLASH=0.30,2.50
DEFAULT_PRICES = {
    "gemini-3.5-flash": (0.50, 3.00),       # placeholder — verify at ai.google.dev/pricing before paid use
    "gemini-3.5-flash-lite": (0.10, 0.40),  # placeholder
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
}


def price(model: str) -> tuple[float, float]:
    env = os.environ.get("PRICE_" + model.upper().replace("-", "_").replace(".", "_"))
    if env:
        a, b = env.split(",")
        return float(a), float(b)
    return DEFAULT_PRICES.get(model, (1.25, 10.0))  # unknown model → assume expensive


# Video token rate (Gemini docs: ~300 tok/s at default media resolution incl. audio,
# ~100 tok/s at low resolution). We analyze at low resolution by default.
VIDEO_TOKENS_PER_SEC = {"low": 89, "default": 300}  # low measured ≈ 89 tok/s incl. audio (Dec 2026)

# Gemini API tier: "free" (AI Studio free tier: $0, YouTube input <= 8 h/day, low RPM; Google may use
# free-tier data to improve products) or "paid" (billing enabled on the key's Google Cloud project).
GEMINI_TIER = os.environ.get("GEMINI_TIER", "free")
FREE_YT_SECONDS_PER_DAY = int(os.environ.get("GEMINI_FREE_YT_SECONDS_PER_DAY", str(int(8 * 3600 * 0.95))))
GEMINI_RPM = float(os.environ.get("GEMINI_RPM", "5" if GEMINI_TIER == "free" else "60"))

# Monthly budget (USD) — hard stop for paid APIs. Can be changed from admin dashboard.
DEFAULT_MONTHLY_BUDGET_USD = float(os.environ.get("EPEE_MONTHLY_BUDGET_USD", "0"))
# Any single batch whose estimate exceeds this needs explicit approval (`cli.py approve`).
APPROVAL_THRESHOLD_USD = float(os.environ.get("EPEE_APPROVAL_THRESHOLD_USD", "1.0"))

YOUTUBE_DAILY_QUOTA = int(os.environ.get("YOUTUBE_DAILY_QUOTA", "10000"))

USER_AGENT = "epee-lab/1.0 (private research database; polite crawler)"
