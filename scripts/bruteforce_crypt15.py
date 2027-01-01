import hmac
import os
import string
import argparse
import javaobj
import sys
import zlib
from getpass import getpass
from hashlib import sha256
from Crypto.Cipher import AES

TAG_SIZE = 16
BACK = 32  # 16-byte GCM tag + 16-byte trailing footer
MAX_SCAN = 512


def _generate_hmac_of_hmac(key_stream: bytes) -> tuple[bytes, bytes]:
    inner = hmac.new(b"\x00" * 32, key_stream, sha256).digest()
    key = hmac.new(inner, b"backup encryption\x01", sha256).digest()
    return key, key_stream


def _extract_encrypted_key(keyfile: bytes) -> tuple[bytes, bytes]:
    key_stream = b"".join(
        byte.to_bytes(1, "big", signed=True) for byte in javaobj.loads(keyfile)
    )
    return _generate_hmac_of_hmac(key_stream)


def _has_zlib_header(data: bytes) -> bool:
    return len(data) >= 2 and (((data[0] << 8) + data[1]) % 31 == 0)


def _format_match(
    iv_offset: int,
    payload_offset: int,
    iv: bytes,
    tag: bytes,
    footer: bytes,
    compressed: bytes,
    database_bytes: bytes,
) -> str:
    return "\n".join(
        [
            "",
            "=== Crypt15 Match Verified ===",
            f"  IV offset      : {iv_offset} (slice [{iv_offset}:{iv_offset + 16}], hex: {iv.hex()})",
            f"  Payload offset : {payload_offset} (ciphertext [{payload_offset}:-{BACK}])",
            f"  GCM tag        : {tag.hex()} ([-{BACK}:-{BACK + TAG_SIZE}])",
            f"  Footer tail    : {footer.hex()}",
            f"  Compressed hdr : {compressed[:10].hex()} ({compressed[:10]!r})",
            f"  SQLite magic   : {database_bytes[:16]!r}",
            f"  SQLite size    : {len(database_bytes):,} bytes",
            "==============================",
        ]
    )


def _find_crypt15_offsets(database: bytes, main_key: bytes) -> tuple[int, int, bytes, bytes] | None:
    tag = database[-BACK : -BACK + TAG_SIZE]
    limit = min(MAX_SCAN, len(database) - BACK)

    iv_candidates = list(dict.fromkeys([8, 7, *range(limit)]))
    db_candidates = list(dict.fromkeys([135, database[0] + 1, database[0] + 2, *range(limit)]))
    sample_end = min(len(database), max(iv_candidates + db_candidates) + 16)
    header_sample = database[:sample_end]

    print(
        f"[*] Scanning crypt15 offsets "
        f"(IVs: {len(iv_candidates)}, payloads: {len(db_candidates)}, tag_back: {BACK})..."
    )

    for i in iv_candidates:
        iv = database[i : i + 16]
        if len(iv) < 16:
            continue

        for j in db_candidates:
            if j + 2 > len(header_sample):
                continue
            if not _has_zlib_header(AES.new(main_key, AES.MODE_GCM, iv).decrypt(header_sample[j : j + 2])):
                continue

            ciphertext = database[j:-BACK]
            if not ciphertext:
                continue

            try:
                compressed = AES.new(main_key, AES.MODE_GCM, iv).decrypt_and_verify(ciphertext, tag)
                db = zlib.decompress(compressed)
            except (ValueError, zlib.error):
                continue

            if db.startswith(b"SQLite"):
                return i, j, compressed, db

    return None


def _parse_args(parser: argparse.ArgumentParser, argv: list[str] | None = None) -> argparse.Namespace:
    parser.add_argument(
        "-b",
        "--backup",
        dest="backup",
        default=None,
        help="Path to crypt15 backup file (default: wa.db.crypt15)",
    )
    parser.add_argument(
        "-k",
        "--key",
        dest="key",
        default=None,
        nargs="?",
        help="Path to key file or 64-digit hex key (default: encrypted_backup.key)",
    )
    args = parser.parse_args(argv)

    if args.backup is None:
        args.backup = "wa.db.crypt15"
    if args.key is None and args.backup.endswith("crypt15") and os.path.isfile("encrypted_backup.key"):
        args.key = "encrypted_backup.key"
    elif args.key is None and args.backup.endswith("crypt15"):
        args.key = getpass("Enter your encryption key: ")
    elif args.key is None:
        args.key = "encrypted_backup.key"

    return args


def _load_main_key(key_arg: str) -> bytes:
    hex_key = key_arg.replace(" ", "")
    if os.path.isfile(key_arg):
        with open(key_arg, "rb") as key_file:
            main_key, _ = _extract_encrypted_key(key_file.read())
        return main_key
    if len(hex_key) == 64 and all(char in string.hexdigits for char in hex_key):
        return bytes.fromhex(hex_key)
    raise ValueError("Key must be an existing key file or a 64-digit hex key.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Brute-force WhatsApp crypt15 offsets.")
    args = _parse_args(parser, argv)

    try:
        main_key = _load_main_key(args.key)
    except ValueError as exc:
        parser.error(str(exc))

    with open(args.backup, "rb") as db_file:
        database = db_file.read()

    if len(database) < BACK + TAG_SIZE:
        print("[!] Error: File too short for footer and GCM tag.")
        return 1

    match = _find_crypt15_offsets(database, main_key)
    if match is None:
        print(f"[!] Not found within MAX_SCAN={MAX_SCAN}. Try increasing MAX_SCAN.")
        return 1

    iv_offset, payload_offset, compressed, db = match
    print(
        _format_match(
            iv_offset=iv_offset,
            payload_offset=payload_offset,
            iv=database[iv_offset : iv_offset + 16],
            tag=database[-BACK : -BACK + TAG_SIZE],
            footer=database[-16:],
            compressed=compressed,
            database_bytes=db,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())