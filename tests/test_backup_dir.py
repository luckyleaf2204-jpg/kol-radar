"""Owner 2026-12-15: the copies may live on another disk (INSIDER_BACKUP_DIR)."""
import json
import shutil
from collections import namedtuple

from insiders import backup as B


def test_backup_restore_and_free_check_use_the_other_disk(tmp_path, monkeypatch):
    state, other = tmp_path / "state", tmp_path / "other" / "bk"
    state.mkdir()
    monkeypatch.setenv("INSIDER_BACKUP_DIR", str(other))
    (state / "insider_watch.json").write_text(json.dumps({"v": 1}), encoding="utf-8")
    asked = []
    U = namedtuple("U", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: (asked.append(str(p)), U(9e12, 0, 9e12))[1])
    out = B.backup(state, reason="start")
    assert out.parent == other and asked == [str(other)] and not (state / B.DIR).exists()
    assert B.verify(out) == [] and [b["dir"] for b in B.backups(state)] == [out.name]
    (state / "insider_watch.json").write_text(json.dumps({"v": 2}), encoding="utf-8")
    B.restore(out, state)
    assert json.loads((state / "insider_watch.json").read_text(encoding="utf-8")) == {"v": 1}
    monkeypatch.delenv("INSIDER_BACKUP_DIR")
    assert B.root_dir(state) == state / B.DIR
