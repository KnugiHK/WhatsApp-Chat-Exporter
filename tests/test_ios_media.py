import os
import plistlib
import sqlite3
import pytest
from pathlib import Path
from Whatsapp_Chat_Exporter.ios_media_handler import BackupExtractor
from Whatsapp_Chat_Exporter.utility import WhatsAppIdentifier

import sqlite3
from types import SimpleNamespace
from Whatsapp_Chat_Exporter.ios_media_handler import BackupExtractor


# iOS media extraction

def _bplist_metadata() -> bytes:
    return plistlib.dumps(
        {
            "$objects": [
                "$null",
                {"Birth": 1700000000, "LastModified": 1700000000},
            ]
        },
        fmt=plistlib.FMT_BINARY,
    )


def _setup_backup(tmp_path: Path, files: dict[str, bytes], rows: list[tuple[str, str, int]]) -> Path:
    identifiers = WhatsAppIdentifier
    base_dir = tmp_path / "backup"
    base_dir.mkdir(parents=True)

    for file_id, content in files.items():
        subdir = base_dir / file_id[:2]
        subdir.mkdir(parents=True, exist_ok=True)
        (subdir / file_id).write_bytes(content)

    manifest = sqlite3.connect(base_dir / "Manifest.db")
    manifest.execute(
        "CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    meta = _bplist_metadata()
    for file_id, rel_path, flags in rows:
        manifest.execute(
            "INSERT INTO Files VALUES (?, ?, ?, ?, ?)",
            (file_id, identifiers.DOMAIN, rel_path, flags, meta),
        )
    manifest.commit()
    manifest.close()
    return base_dir


def test_extract_media_replaces_stale_file_blocking_manifest_directory(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    identifiers = WhatsAppIdentifier

    base_dir = _setup_backup(
        tmp_path,
        files={"ab1234567890": b"img-bytes"},
        rows=[
            ("dir0000000", "a", 2),
            ("ab1234567890", "a/x.jpg", 1),
        ],
    )

    # Pre-existing regular file sitting where Manifest.db lists directory "a"
    domain_dir = tmp_path / identifiers.DOMAIN
    domain_dir.mkdir()
    (domain_dir / "a").write_text("stale file", encoding="utf-8")

    extractor = BackupExtractor(str(base_dir), identifiers, 1024)
    extractor._extract_media_files()

    extracted = domain_dir / "a" / "x.jpg"
    assert (domain_dir / "a").is_dir()
    assert extracted.is_file()
    assert extracted.read_bytes() == b"img-bytes"


def test_extract_media_replaces_stale_ancestor_blocking_nested_directory_row(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    identifiers = WhatsAppIdentifier

    base_dir = _setup_backup(
        tmp_path,
        files={"cd1234567890": b"nested-bytes"},
        rows=[
            ("dir0000001", "a/b", 2),
            ("cd1234567890", "a/b/c.jpg", 1),
        ],
    )

    # Stale file blocks intermediate ancestor "a" while Manifest lists directory "a/b"
    domain_dir = tmp_path / identifiers.DOMAIN
    domain_dir.mkdir()
    (domain_dir / "a").write_text("stale ancestor file", encoding="utf-8")

    extractor = BackupExtractor(str(base_dir), identifiers, 1024)
    extractor._extract_media_files()

    extracted = domain_dir / "a" / "b" / "c.jpg"
    assert (domain_dir / "a" / "b").is_dir()
    assert extracted.is_file()
    assert extracted.read_bytes() == b"nested-bytes"


def test_extract_media_replaces_stale_ancestor_blocking_nested_file_without_dir_row(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    identifiers = WhatsAppIdentifier

    base_dir = _setup_backup(
        tmp_path,
        files={"ef1234567890": b"direct-nested-bytes"},
        rows=[
            # No preceding flags=2 directory rows
            ("ef1234567890", "deep/nested/dir/photo.jpg", 1),
        ],
    )

    # Stale file blocks top-level ancestor "deep"
    domain_dir = tmp_path / identifiers.DOMAIN
    domain_dir.mkdir()
    (domain_dir / "deep").write_text("stale top-level blocker", encoding="utf-8")

    extractor = BackupExtractor(str(base_dir), identifiers, 1024)
    extractor._extract_media_files()

    extracted = domain_dir / "deep" / "nested" / "dir" / "photo.jpg"
    assert extracted.is_file()
    assert extracted.read_bytes() == b"direct-nested-bytes"


def test_extract_media_replaces_symlink_blocking_directory(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    identifiers = WhatsAppIdentifier

    base_dir = _setup_backup(
        tmp_path,
        files={"111234567890": b"symlink-test-bytes"},
        rows=[
            ("dir0000002", "linked_dir", 2),
            ("111234567890", "linked_dir/note.txt", 1),
        ],
    )

    domain_dir = tmp_path / identifiers.DOMAIN
    domain_dir.mkdir()
    target = tmp_path / "outside_target.txt"
    target.write_text("do not delete target", encoding="utf-8")

    try:
        os.symlink(target, domain_dir / "linked_dir")
    except OSError as exc:
        pytest.skip(f"Symlink creation not permitted in this environment: {exc}")

    extractor = BackupExtractor(str(base_dir), identifiers, 1024)
    extractor._extract_media_files()

    extracted = domain_dir / "linked_dir" / "note.txt"
    assert not (domain_dir / "linked_dir").is_symlink()
    assert (domain_dir / "linked_dir").is_dir()
    assert extracted.read_bytes() == b"symlink-test-bytes"
    # Verify the symlink itself was unlinked without harming its target
    assert target.read_text(encoding="utf-8") == "do not delete target"

# iOS media handler

def test_extract_media_files_creates_nested_directories(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    with sqlite3.connect(backup_dir / "Manifest.db") as manifest:
        manifest.execute(
            "CREATE TABLE Files "
            "(fileID TEXT, domain TEXT, relativePath TEXT, "
            "flags INTEGER, file BLOB)"
        )
        manifest.execute(
            "INSERT INTO Files VALUES (?, ?, ?, ?, ?)",
            ("unused", "WhatsApp.shared", "parent/child", 2, None),
        )

    monkeypatch.chdir(tmp_path)
    identifiers = SimpleNamespace(DOMAIN="WhatsApp.shared")

    extractor = BackupExtractor(backup_dir, identifiers, decrypt_chunk_size=0)
    extractor._extract_media_files()

    assert (tmp_path / "WhatsApp.shared" / "parent" / "child").is_dir()
