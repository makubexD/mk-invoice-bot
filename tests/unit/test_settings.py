"""Tests for the process settings (D147)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from invoicebot.settings import Settings


def test_settings_helper_sandbox_defaults_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """D147: with no env vars, the sandbox is off and the temp cap is 256 MB."""
    monkeypatch.delenv("HELPER_SANDBOX", raising=False)
    monkeypatch.delenv("HELPER_TMP_MB", raising=False)

    settings = Settings()

    assert settings.helper_sandbox is False
    assert settings.helper_tmp_mb == 256


def test_settings_helper_sandbox_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """D147: HELPER_SANDBOX and HELPER_TMP_MB override the defaults."""
    monkeypatch.setenv("HELPER_SANDBOX", "1")
    monkeypatch.setenv("HELPER_TMP_MB", "64")

    settings = Settings()

    assert settings.helper_sandbox is True
    assert settings.helper_tmp_mb == 64


@pytest.mark.parametrize("value", ["0", "-1"])
def test_settings_helper_tmp_mb_below_one_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """D147: a temp cap below 1 MB fails at startup, not at the first browser fetch."""
    monkeypatch.setenv("HELPER_TMP_MB", value)

    with pytest.raises(ValidationError, match="helper_tmp_mb"):
        Settings()


def test_directory_dir_defaults_to_the_config_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-5.8: with DIRECTORY_PATH unset the directory is read beside the config file."""
    monkeypatch.delenv("DIRECTORY_PATH", raising=False)

    settings = Settings(config_path=Path("/c/config.yaml"))

    assert settings.directory_dir == Path("/c")


def test_directory_dir_follows_directory_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-5.8: DIRECTORY_PATH names the folder holding stores/ and portals/."""
    monkeypatch.setenv("DIRECTORY_PATH", "/x")

    assert Settings(config_path=Path("/c/config.yaml")).directory_dir == Path("/x")
