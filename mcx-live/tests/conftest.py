from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def mcx_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MCX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MCX_DB_PATH", str(tmp_path / "data" / "mcx.db"))
    monkeypatch.setenv("MCX_LOCK_PATH", str(tmp_path / "data" / "mcx.lock"))
    monkeypatch.setenv("MCX_API_SECRET", "test-secret-value-32chars-minimum")
    monkeypatch.setenv("MCX_FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MCX_LIVE_ENABLED", "false")
    monkeypatch.setenv("MCX_MODE", "PAPER")
    monkeypatch.delenv("UPSTOX_ANALYTICS_TOKEN", raising=False)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return tmp_path
