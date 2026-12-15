"""Settings: ports, output folder, secrets (only from gitignored .env files / the environment)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

PACKAGE_DIR = Path(__file__).resolve().parent
OUT_DIR = PACKAGE_DIR / "out"  # gitignored: collected data stays on this PC
ENV_FILE = PACKAGE_DIR / ".env"  # gitignored: MARKETING_IMPORT_KEY, optional Ollama overrides
OLLAMA_SECRETS_FILE = Path.home() / ".claude-os" / "secrets" / "aaziko-ollama.env"

MODEL = "qwen3.8:27b"

# Which logged-in browser serves which platform (found on 2026-12-14 by reading open pages):
# 9444 = SiteBlitz Chrome (Instagram @siteblitzhq, Threads @siteblitzhq, LinkedIn "Site Blitz"),
# 9446 = Meta Chrome (Facebook "Siteblitz"). X was signed in on neither.
DEFAULT_PORTS = {"instagram": 9444, "threads": 9444, "linkedin": 9444, "facebook": 9446, "x": 9444}

# The brand's own handle per platform, used at the end of a draft.
BRAND_HANDLES = {
    "instagram": "@siteblitzhq",
    "threads": "@siteblitzhq",
    "linkedin": "Site Blitz",
    "facebook": "SiteBlitz",
    "x": "siteblitz.in",
}
BRAND_SITE = "siteblitz.in"


def _merged_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for path in (OLLAMA_SECRETS_FILE, ENV_FILE):
        if path.exists():
            values.update({k: v for k, v in dotenv_values(path).items() if v is not None})
    values.update({k: v for k, v in os.environ.items() if k.startswith(("AAZIKO_OLLAMA", "MARKETING_"))})
    return values


@dataclass(frozen=True)
class Secrets:
    ollama_url: str
    ollama_key: str
    import_key: str

    def __repr__(self) -> str:  # never print a key by accident
        return f"Secrets(ollama_url={self.ollama_url!r}, ollama_key=***, import_key=***)"


def load_secrets() -> Secrets:
    env = _merged_env()
    return Secrets(
        ollama_url=(env.get("AAZIKO_OLLAMA_URL") or "").rstrip("/"),
        ollama_key=env.get("AAZIKO_OLLAMA_API_KEY") or "",
        import_key=env.get("MARKETING_IMPORT_KEY") or "",
    )
