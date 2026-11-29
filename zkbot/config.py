"""Settings come from environment variables (or a local .env file).

Secrets never live in the code or in git.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    guesty_client_id: str
    guesty_client_secret: str
    data_dir: Path
    telegram_token: str = ""
    telegram_admin_ids: frozenset[int] = frozenset()

    @property
    def token_cache_path(self) -> Path:
        return self.data_dir / "guesty_token.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "zkbot.db"


def load_settings() -> Settings:
    _load_dotenv()
    missing = [k for k in ("GUESTY_CLIENT_ID", "GUESTY_CLIENT_SECRET") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Trūksta nustatymų: {', '.join(missing)} (žr. .env.example)")
    return Settings(
        guesty_client_id=os.environ["GUESTY_CLIENT_ID"],
        guesty_client_secret=os.environ["GUESTY_CLIENT_SECRET"],
        data_dir=Path(os.environ.get("ZKBOT_DATA_DIR", "data")),
        telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_admin_ids=frozenset(
            int(x) for x in os.environ.get("TELEGRAM_ADMIN_IDS", "").replace(" ", "").split(",") if x
        ),
    )
