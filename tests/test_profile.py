"""The core is independent of the Lumora demo: safe defaults, demo only through its profile."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tally.config import Settings, load_settings
from tally.schema.semantic import load_semantic_layer

ROOT = Path(__file__).resolve().parents[1]
LUMORA = ROOT / "examples" / "lumora"
TALLY = ROOT / "src" / "tally"
# The demo package itself, plus the files that only *name* it (the `seed` command and the profile setting).
DEMO_ONLY = {TALLY / "demo", TALLY / "cli.py", TALLY / "config.py"}


def test_core_sources_do_not_mention_the_demo_company() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in TALLY.rglob("*.py")
        if not any(path.is_relative_to(d) for d in DEMO_ONLY) and re.search(r"lumora", path.read_text(), re.I)
    ]
    assert offenders == []


def test_defaults_never_seed_and_use_the_real_date(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TALLY_SEED_DEMO", "TALLY_TODAY", "TALLY_SEMANTIC_LAYER_FILE"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)
    assert settings.seed_demo is False and settings.today is None
    assert not str(settings.semantic_layer_file).startswith("examples")


def test_env_file_variable_selects_the_demo_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("TALLY_ENV_FILE", str(LUMORA / "lumora.env"))
    settings = load_settings()
    assert settings.seed_demo is True and str(settings.today) == "2026-10-01"
    assert load_semantic_layer(settings.semantic_layer_file).company == "Lumora"


def test_without_env_file_variable_dotenv_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TALLY_ENV_FILE")
    monkeypatch.delenv("TALLY_MAX_ROWS", raising=False)
    (tmp_path / ".env").write_text("TALLY_MAX_ROWS=7\n")
    assert load_settings().max_rows == 7
