"""Local credential store for the CLI.

The platform authenticates with an HttpOnly session cookie plus a readable CSRF
cookie. A scripted client therefore stores the session token (never the
password) under the user's profile directory, one entry per base URL. On POSIX
the file is chmod 0600; on Windows os.chmod only toggles the read-only bit, so
the token relies on the ACL inherited from the user profile. Environment
variables win over the file so CI never needs it.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from .timeutil import iso, utcnow

ENV_CONFIG = "OCEANUS_CONFIG"
ENV_BASE_URL = "OCEANUS_BASE_URL"
ENV_SESSION_TOKEN = "OCEANUS_SESSION_TOKEN"
ENV_CSRF_TOKEN = "OCEANUS_CSRF_TOKEN"
ENV_USERNAME = "OCEANUS_USERNAME"
ENV_PASSWORD = "OCEANUS_PASSWORD"


def default_config_path() -> Path:
    override = os.environ.get(ENV_CONFIG)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".oceanus" / "credentials.json"


@dataclass
class StoredCredential:
    base_url: str
    username: str
    session_token: str
    csrf_token: str
    saved_at: Optional[datetime] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "base_url": self.base_url,
            "username": self.username,
            "session_token": self.session_token,
            "csrf_token": self.csrf_token,
            "saved_at": iso(self.saved_at or utcnow()),
        }


class CredentialStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else default_config_path()

    def load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "default": None, "profiles": {}}
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "default": None, "profiles": {}}
        data.setdefault("version", 1)
        data.setdefault("default", None)
        data.setdefault("profiles", {})
        return data

    def save(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, sort_keys=True)
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=str(self.path.parent), delete=False
        )
        try:
            with handle:
                handle.write(payload)
            os.replace(handle.name, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except BaseException:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
            raise

    def get(self, base_url: str) -> Optional[StoredCredential]:
        data = self.load()
        entry = data.get("profiles", {}).get(base_url)
        if not isinstance(entry, dict):
            return None
        return StoredCredential(
            base_url=base_url,
            username=str(entry.get("username", "")),
            session_token=str(entry.get("session_token", "")),
            csrf_token=str(entry.get("csrf_token", "")),
            saved_at=None,
        )

    def put(self, credential: StoredCredential) -> None:
        data = self.load()
        data["profiles"][credential.base_url] = credential.as_dict()
        data["default"] = credential.base_url
        self.save(data)

    def drop(self, base_url: str) -> bool:
        data = self.load()
        profiles = data.get("profiles", {})
        if base_url not in profiles:
            return False
        profiles.pop(base_url, None)
        if data.get("default") == base_url:
            data["default"] = next(iter(profiles), None)
        self.save(data)
        return True

    def default_base_url(self) -> Optional[str]:
        value = self.load().get("default")
        return str(value) if value else None
