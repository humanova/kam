"""A backup keeps findings and accounts; it does not copy gigabytes of texts along."""
import sqlite3

from kamplatform import backup


def _db(path, table):
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE {table} (x)")
    con.execute(f"INSERT INTO {table} VALUES ('kept')")
    con.commit()
    con.close()


def test_a_large_overlay_stays_out_and_restoring_leaves_it_alone(tmp_path, monkeypatch):
    p, o, root = tmp_path / "platform.sqlite", tmp_path / "overlay.sqlite", tmp_path / "bk"
    _db(p, "claims"), _db(o, "records")
    small = backup.create_backup(platform_db=p, overlay_db=o, backup_root=root)
    assert (root / small["snapshot_id"] / "overlay.sqlite").exists() and "overlay_left_out" not in small

    monkeypatch.setenv("KAM_BACKUP_OVERLAY_MAX_MB", "0.001")
    big = backup.create_backup(platform_db=p, overlay_db=o, backup_root=root)
    assert big["overlay_left_out"]["bytes"] == o.stat().st_size
    assert not (root / big["snapshot_id"] / "overlay.sqlite").exists()
    assert backup.verify_backup(big["snapshot_id"], backup_root=root)["valid"]

    before = o.read_bytes()
    con = sqlite3.connect(p); con.execute("DELETE FROM claims"); con.commit(); con.close()
    done = backup.restore_backup(big["snapshot_id"], platform_db=p, overlay_db=o, backup_root=root)
    assert done["restored_files"] == ["platform.sqlite"] and o.read_bytes() == before
    assert sqlite3.connect(p).execute("SELECT x FROM claims").fetchall() == [("kept",)]
