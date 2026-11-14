"""Unit tests for the CLI credential file."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

import pytest

from oceanus_client.credentials import CredentialStore, StoredCredential


@pytest.fixture
def temp_dir():
    # pytest's tmp_path inherits a restricted ACL on this Windows host; a plain
    # TemporaryDirectory keeps the suite runnable without --basetemp overrides.
    with tempfile.TemporaryDirectory() as name:
        yield Path(name)


def test_round_trip_default_and_drop(temp_dir) -> None:
    store = CredentialStore(temp_dir / "credentials.json")
    assert store.load()["profiles"] == {}
    assert store.get("http://127.0.0.1:8000") is None

    store.put(
        StoredCredential(
            base_url="http://127.0.0.1:8000",
            username="admin",
            session_token="session-token",
            csrf_token="csrf-token",
        )
    )
    stored = store.get("http://127.0.0.1:8000")
    assert stored is not None
    assert stored.username == "admin"
    assert stored.session_token == "session-token"
    assert stored.csrf_token == "csrf-token"
    assert store.default_base_url() == "http://127.0.0.1:8000"

    data = json.loads((temp_dir / "credentials.json").read_text(encoding="utf-8"))
    assert data["profiles"]["http://127.0.0.1:8000"]["saved_at"].endswith("Z")

    assert store.drop("http://127.0.0.1:8000") is True
    assert store.get("http://127.0.0.1:8000") is None
    assert store.default_base_url() is None
    assert store.drop("http://127.0.0.1:8000") is False


@pytest.mark.skipif(os.name == "nt", reason="chmod 0600 is a POSIX guarantee")
def test_file_mode_is_private_on_posix(temp_dir) -> None:
    path = temp_dir / "credentials.json"
    store = CredentialStore(path)
    store.put(StoredCredential("http://x", "u", "s", "c"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_malformed_file_degrades_to_empty(temp_dir) -> None:
    path = temp_dir / "credentials.json"
    path.write_text("{not json", encoding="utf-8")
    store = CredentialStore(path)
    assert store.load()["profiles"] == {}
    assert store.get("http://x") is None


def test_put_replaces_the_file_atomically(temp_dir) -> None:
    path = temp_dir / "credentials.json"
    store = CredentialStore(path)
    store.put(StoredCredential("http://a", "u1", "s1", "c1"))
    store.put(StoredCredential("http://b", "u2", "s2", "c2"))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["default"] == "http://b"
    assert set(data["profiles"]) == {"http://a", "http://b"}
    assert [item.name for item in temp_dir.iterdir()] == ["credentials.json"]
