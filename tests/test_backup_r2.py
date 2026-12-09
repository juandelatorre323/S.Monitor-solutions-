import datetime as dt
import os
import sqlite3

import pytest

import backup_r2

EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
KEY_ID, SECRET = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
WHEN = dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc)


def _sig(headers):
    return headers["authorization"].rsplit("Signature=", 1)[1]


def test_signature_matches_aws_get_object_example():
    h = backup_r2.sign_request("GET", "examplebucket.s3.amazonaws.com", "/test.txt", {},
                               {"Range": "bytes=0-9"}, EMPTY, KEY_ID, SECRET, region="us-east-1", now=WHEN)
    assert _sig(h) == "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"


def test_signature_matches_aws_list_objects_example():
    h = backup_r2.sign_request("GET", "examplebucket.s3.amazonaws.com", "/", {"max-keys": "2", "prefix": "J"},
                               {}, EMPTY, KEY_ID, SECRET, region="us-east-1", now=WHEN)
    assert _sig(h) == "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"


@pytest.fixture
def instance(tmp_path, monkeypatch):
    inst = tmp_path / "instance"
    inst.mkdir()
    monkeypatch.setattr(backup_r2, "INSTANCE", str(inst))
    monkeypatch.setattr(backup_r2, "KEY_FILE", str(inst / "backup.key"))
    monkeypatch.setattr(backup_r2, "SETTINGS_FILE", str(inst / "r2-backup.ini"))
    monkeypatch.setattr(backup_r2, "LOCAL_DIR", str(inst / "backups"))
    monkeypatch.delenv("TIMECLOCK_DB", raising=False)
    con = sqlite3.connect(inst / "timeclock.db")
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.executemany("INSERT INTO employees (name) VALUES (?)", [("Ana",), ("Ben",)])
    con.commit()
    con.close()
    (inst / "photos").mkdir()
    (inst / "photos" / "1.jpg").write_bytes(b"jpegbytes")
    return inst


def test_local_backup_restores_database_and_photos(instance, tmp_path, capsys):
    backup_r2.main(["init"])
    key = (instance / "backup.key").read_bytes()
    backup_r2.main(["init"])  # a second init never replaces the key
    assert (instance / "backup.key").read_bytes() == key

    backup_r2.main(["backup", "--local-only"])
    [name] = os.listdir(instance / "backups")
    enc = (instance / "backups" / name).read_bytes()
    assert b"Ana" not in enc and b"jpegbytes" not in enc  # nothing readable leaves unencrypted

    out = tmp_path / "restored"
    backup_r2.main(["restore", str(instance / "backups" / name), "--to", str(out)])
    assert "integrity check: ok" in capsys.readouterr().out
    con = sqlite3.connect(out / "timeclock.db")
    assert con.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 2
    con.close()
    assert (out / "photos" / "1.jpg").read_bytes() == b"jpegbytes"


def test_restore_refuses_a_non_empty_folder(instance, tmp_path):
    backup_r2.main(["init"])
    backup_r2.main(["backup", "--local-only"])
    [name] = os.listdir(instance / "backups")
    with pytest.raises(SystemExit, match="not empty"):
        backup_r2.main(["restore", str(instance / "backups" / name), "--to", str(instance)])


def test_wrong_key_is_reported(instance, tmp_path):
    from cryptography.fernet import Fernet
    backup_r2.main(["init"])
    backup_r2.main(["backup", "--local-only"])
    [name] = os.listdir(instance / "backups")
    (instance / "backup.key").write_bytes(Fernet.generate_key())
    with pytest.raises(SystemExit, match="Could not decrypt"):
        backup_r2.main(["restore", str(instance / "backups" / name), "--to", str(tmp_path / "r")])


def test_upload_needs_settings(instance):
    backup_r2.main(["init"])
    with pytest.raises(SystemExit, match="Missing R2 settings"):
        backup_r2.main(["backup"])
    assert not (instance / "backups").exists()  # nothing written when settings are missing
