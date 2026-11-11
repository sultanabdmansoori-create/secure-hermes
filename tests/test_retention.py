"""NFR7 retention of the content copies on disk (secure_hermes.retention, app.purge_once)."""

from __future__ import annotations

import os
import time

from secure_hermes.app import purge_once
from secure_hermes.retention import UPLOADS_TTL_S, purge_older_than


def _aged(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


def test_old_files_go_and_recent_ones_stay(tmp_path):
    old = _aged(tmp_path / "inbox" / "old.docx", UPLOADS_TTL_S + 60)
    new = _aged(tmp_path / "inbox" / "new.docx", 60)
    assert purge_older_than(tmp_path, UPLOADS_TTL_S) == 1
    assert not old.exists() and new.exists()


def test_symlinks_are_removed_never_followed(tmp_path):
    outside = _aged(tmp_path / "outside" / "keep.txt", UPLOADS_TTL_S + 60)
    root = tmp_path / "uploads"
    root.mkdir()
    (root / "link.txt").symlink_to(outside)
    purge_older_than(root, UPLOADS_TTL_S)
    assert outside.exists() and not (root / "link.txt").is_symlink()


def test_missing_folder_is_not_an_error(tmp_path):
    assert purge_older_than(tmp_path / "absent", 1) == 0


def test_purge_round_covers_uploads_and_workspace_and_is_audited(gateway):
    up = _aged(gateway.settings.uploads_dir / "a.pdf", UPLOADS_TTL_S + 60)
    ws_recent = _aged(gateway.settings.workspace_dir / "brief.md", UPLOADS_TTL_S + 60)  # kept: 30-day rule
    counts = purge_once(gateway)
    assert counts["uploads"] == 1 and counts["workspace"] == 0
    assert not up.exists() and ws_recent.exists()
    actions = [a for (a,) in gateway.audit._db.execute("SELECT action FROM audit_event")]
    assert "retention.purge" in actions
