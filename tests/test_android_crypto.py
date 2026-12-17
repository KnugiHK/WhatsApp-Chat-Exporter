from concurrent.futures import ThreadPoolExecutor
from unittest.mock import call, patch
from Crypto.Cipher import AES
import pytest
import zlib
from Whatsapp_Chat_Exporter.android_crypt import (
    CRYPT14_OFFSETS,
    InvalidFileFormatError,
    OffsetNotFoundError,
    _decrypt_crypt14,
)

import logging
from types import SimpleNamespace
import pytest
from Whatsapp_Chat_Exporter.__main__ import decrypt_android_backup


# Crypt14 decryption

MOCK_OFFSETS = [
    {"iv": 10, "db": 50},
    {"iv": 20, "db": 60},
    {"iv": 30, "db": 70},
]

# Must be at least 191 bytes to pass the initial file length check
DUMMY_DB = b"dummy_encrypted_database_bytes".ljust(200, b"\x00")
DUMMY_KEY = b"0" * 32
EXPECTED_DECRYPTED = b"SQLite format 3\x00decrypted_content"


@patch("Whatsapp_Chat_Exporter.android_crypt.CRYPT14_OFFSETS", MOCK_OFFSETS)
@patch("Whatsapp_Chat_Exporter.android_crypt._attempt_decrypt_task")
def test_decrypt_crypt14_succeeds_on_first_offset(mock_attempt):
    """Should immediately return decrypted bytes if the first known offset matches."""
    mock_attempt.return_value = EXPECTED_DECRYPTED

    result = _decrypt_crypt14(DUMMY_DB, DUMMY_KEY)

    assert result == EXPECTED_DECRYPTED
    assert mock_attempt.call_count == 1
    mock_attempt.assert_called_once_with((10, 26, 50), DUMMY_DB, DUMMY_KEY)


@patch("Whatsapp_Chat_Exporter.android_crypt.CRYPT14_OFFSETS", MOCK_OFFSETS)
@patch("Whatsapp_Chat_Exporter.android_crypt._attempt_decrypt_task")
def test_decrypt_crypt14_skips_none_and_succeeds_on_later_offset(mock_attempt):
    """
    Regression test: When earlier known offsets return None, the loop must
    continue trying subsequent offsets in order instead of returning None prematurely.
    """
    mock_attempt.side_effect = [None, None, EXPECTED_DECRYPTED]

    result = _decrypt_crypt14(DUMMY_DB, DUMMY_KEY)

    assert result == EXPECTED_DECRYPTED
    assert mock_attempt.call_count == 3
    mock_attempt.assert_has_calls(
        [
            call((10, 26, 50), DUMMY_DB, DUMMY_KEY),
            call((20, 36, 60), DUMMY_DB, DUMMY_KEY),
            call((30, 46, 70), DUMMY_DB, DUMMY_KEY),
        ],
        any_order=False,
    )


@patch("concurrent.futures.ProcessPoolExecutor", ThreadPoolExecutor)
@patch("Whatsapp_Chat_Exporter.android_crypt.CRYPT14_OFFSETS", MOCK_OFFSETS)
@patch("Whatsapp_Chat_Exporter.android_crypt._attempt_decrypt_task")
def test_decrypt_crypt14_falls_back_to_bruteforce_when_all_known_fail(mock_attempt):
    """
    When all known offsets return None, _decrypt_crypt14 should not return None
    early; it must exhaust known offsets in order and proceed to brute-force.
    """
    known_tuples = {(10, 26, 50), (20, 36, 60), (30, 46, 70)}

    def side_effect(offset_tuple, database, main_key):
        if offset_tuple in known_tuples:
            return None
        return EXPECTED_DECRYPTED

    mock_attempt.side_effect = side_effect

    result = _decrypt_crypt14(DUMMY_DB, DUMMY_KEY, max_worker=1)

    assert result == EXPECTED_DECRYPTED
    assert mock_attempt.call_count > len(MOCK_OFFSETS)
    assert mock_attempt.call_args_list[: len(MOCK_OFFSETS)] == [
        call((10, 26, 50), DUMMY_DB, DUMMY_KEY),
        call((20, 36, 60), DUMMY_DB, DUMMY_KEY),
        call((30, 46, 70), DUMMY_DB, DUMMY_KEY),
    ]


@patch("concurrent.futures.ProcessPoolExecutor", ThreadPoolExecutor)
@patch("Whatsapp_Chat_Exporter.android_crypt.CRYPT14_OFFSETS", MOCK_OFFSETS)
@patch("Whatsapp_Chat_Exporter.android_crypt._attempt_decrypt_task")
def test_decrypt_crypt14_raises_offset_not_found_after_exhausting_all_options(mock_attempt):
    """
    If both known offsets and brute-force attempts fail, the function should
    raise OffsetNotFoundError rather than returning None.
    """
    mock_attempt.return_value = None

    # Keep right at the 191-byte threshold so brute-force range stays small and fast
    min_valid_db = b"x" * 191
    with pytest.raises(OffsetNotFoundError, match="Could not find the correct offsets"):
        _decrypt_crypt14(min_valid_db, DUMMY_KEY, max_worker=1)

    assert mock_attempt.call_count > len(MOCK_OFFSETS)
    assert mock_attempt.call_args_list[: len(MOCK_OFFSETS)] == [
        call((10, 26, 50), min_valid_db, DUMMY_KEY),
        call((20, 36, 60), min_valid_db, DUMMY_KEY),
        call((30, 46, 70), min_valid_db, DUMMY_KEY),
    ]


def test_decrypt_crypt14_raises_on_file_too_short():
    """Should raise InvalidFileFormatError when database is under 191 bytes."""
    with pytest.raises(InvalidFileFormatError, match="at least 191 bytes"):
        _decrypt_crypt14(b"x" * 190, DUMMY_KEY)


def _build_synthetic_crypt14(plaintext: bytes, key: bytes, iv_offset: int, db_offset: int) -> bytes:
    """
    Constructs a valid synthetic crypt14 byte buffer matching _decrypt_database's layout:
      [header with 16-byte IV at iv_offset] + [ciphertext] + [16-byte GCM tag] + [16-byte trailing padding]
    """
    assert iv_offset + 16 <= db_offset, "IV range overlaps or exceeds db_offset"

    iv = b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10"
    compressed_db = zlib.compress(plaintext)

    cipher = AES.new(key, AES.MODE_GCM, iv)
    ciphertext, tag = cipher.encrypt_and_digest(compressed_db)

    # FOOTER_SIZE = 32: first 16 bytes are the GCM tag, remaining 16 bytes are trailing footer bytes
    footer = tag + (b"\x00" * 16)

    header = bytearray(db_offset)
    header[iv_offset : iv_offset + 16] = iv

    full_file = bytes(header) + ciphertext + footer
    assert len(full_file) >= 191, "Synthetic file must be at least 191 bytes without trailing padding"
    return full_file


def test_decrypt_crypt14_end_to_end_with_non_first_known_offset():
    """
    End-to-end test (no mocks): Encrypts a real zlib+AES-GCM payload at the
    last offset in CRYPT14_OFFSETS. Verifies that earlier non-matching known
    offsets cleanly yield None without aborting, and the valid offset decrypts
    the original SQLite payload.
    """
    assert len(CRYPT14_OFFSETS) >= 2, "Expected multiple entries in CRYPT14_OFFSETS"

    target_offset = CRYPT14_OFFSETS[-1]
    iv_offset = target_offset["iv"]
    db_offset = target_offset["db"]

    main_key = b"A" * 32
    # Make plaintext varied enough so zlib-compressed size + header + 32-byte footer >= 191 bytes
    original_sqlite = b"SQLite format 3\x00" + bytes(range(256))

    synthetic_crypt14 = _build_synthetic_crypt14(
        plaintext=original_sqlite,
        key=main_key,
        iv_offset=iv_offset,
        db_offset=db_offset,
    )

    decrypted = _decrypt_crypt14(synthetic_crypt14, main_key)

    assert decrypted == original_sqlite

# Android backup decryption keys

@pytest.mark.parametrize(
    "key",
    [
        "0O" + "1" * 62,  # a typo: letter O instead of zero
        "ab" * 31,  # too short
        "a" * 63,  # odd length
    ],
)
def test_invalid_key_is_rejected_without_echoing_it(tmp_path, caplog, capsys, key):
    backup = tmp_path / "msgstore.db.crypt15"
    backup.write_bytes(b"not a real backup")
    args = SimpleNamespace(key=key, backup=str(backup))

    with caplog.at_level(logging.DEBUG):
        try:
            result = decrypt_android_backup(args)
        except Exception as e:  # the key must not leak through an exception either
            result = e

    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err + str(result)
    assert result == 1
    assert key not in output
    assert key[2:20] not in output


def _capture_key(monkeypatch):
    seen = {}

    def fake_decrypt_backup(db, key, *args, **kwargs):
        seen["key"] = key.read() if hasattr(key, "read") else key
        return 0

    monkeypatch.setattr(
        "Whatsapp_Chat_Exporter.__main__.android_crypt.decrypt_backup",
        fake_decrypt_backup)
    return seen


def _args(tmp_path, key):
    backup = tmp_path / "msgstore.db.crypt15"
    backup.write_bytes(b"not a real backup")
    return SimpleNamespace(key=key, backup=str(backup), wab=None,
                           db=str(tmp_path / "msgstore.db"), showkey=False,
                           max_bruteforce_worker=1)


def test_hex_key_with_spaces_is_accepted(tmp_path, monkeypatch):
    seen = _capture_key(monkeypatch)
    key = " ".join(["0123456789abcdef"] * 4)

    decrypt_android_backup(_args(tmp_path, key))

    assert seen["key"] == bytes.fromhex(key.replace(" ", ""))


def test_existing_key_file_is_used(tmp_path, monkeypatch):
    seen = _capture_key(monkeypatch)
    key_file = tmp_path / "key"
    key_file.write_bytes(b"key file content")

    decrypt_android_backup(_args(tmp_path, str(key_file)))

    assert seen["key"] == b"key file content"
