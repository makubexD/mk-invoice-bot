"""The migration history stays a single line: one Alembic head (R-K4)."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[2]
_ROOT_REVISION = 'revision = "{name}"\ndown_revision = None\n\n\ndef upgrade() -> None:\n    pass\n'


def test_repo_migrations_have_exactly_one_head() -> None:
    """R-K4 the repo's migrations have exactly one head."""
    heads = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_heads()

    assert len(heads) == 1, f"migrations have {len(heads)} heads: {sorted(heads)}"


def test_two_root_revisions_give_two_heads(tmp_path: Path) -> None:
    """R-K4 two revisions that both start from nothing count as two heads, so the check can fail."""
    versions = tmp_path / "versions"
    versions.mkdir()
    for name in ("aaa", "bbb"):
        (versions / f"{name}.py").write_text(_ROOT_REVISION.format(name=name), encoding="utf-8")

    heads = ScriptDirectory(str(tmp_path)).get_heads()

    assert sorted(heads) == ["aaa", "bbb"]
