"""Configuration from environment variables only.

Credentials are never read from files in this repository, never logged, and
never included in error messages. See .env.example for the variable names.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

# The one and only OAuth scope this server ever requests. It grants read
# access to Search Console data and nothing else; there is no code path that
# asks for the full webmasters scope.
READONLY_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"


class CredentialsMissing(RuntimeError):
    """Raised when required environment variables are not set."""


@dataclass(frozen=True)
class Config:
    client_id: str
    client_secret: str
    refresh_token: str
    default_site: str | None = None


def load_config(env: dict[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    required = {
        "GOOGLE_CLIENT_ID": env.get("GOOGLE_CLIENT_ID", "").strip(),
        "GOOGLE_CLIENT_SECRET": env.get("GOOGLE_CLIENT_SECRET", "").strip(),
        "GOOGLE_REFRESH_TOKEN": env.get("GOOGLE_REFRESH_TOKEN", "").strip(),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise CredentialsMissing(
            "Missing environment variable(s): "
            + ", ".join(missing)
            + ". See the README setup section; credentials belong in your "
            "host's secret store, never in this repository."
        )
    return Config(
        client_id=required["GOOGLE_CLIENT_ID"],
        client_secret=required["GOOGLE_CLIENT_SECRET"],
        refresh_token=required["GOOGLE_REFRESH_TOKEN"],
        default_site=env.get("GSC_DEFAULT_SITE", "").strip() or None,
    )
