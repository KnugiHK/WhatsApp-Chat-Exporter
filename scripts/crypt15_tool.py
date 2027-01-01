import hmac
import os
import secrets
import shlex
import sqlite3
import json
import tempfile
import string
import argparse
import javaobj
import sys
import zlib
from getpass import getpass
from hashlib import sha256
from pathlib import Path
from Crypto.Cipher import AES

TAG_SIZE = 16
BACK = 32  # 16-byte GCM tag + 16-byte trailing footer
MAX_SCAN = 512


def _decode_varint(data: bytes | memoryview, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    limit = len(data)
    while pos < limit:
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("Varint too long")
    raise ValueError("Truncated varint")


def _protobuf_candidates(
    database: bytes,
    max_scan: int,
    probe_starts: tuple[int, ...] = (0, 1, 2, 4, 6, 8),
) -> tuple[list[int], list[int]]:
    """Derive IV and payload start candidates from protobuf wire spans (no seeds)."""
    limit = min(len(database), max_scan)
    view = memoryview(database)
    iv_scored: list[tuple[int, int]] = []
    db_scored: list[tuple[int, int]] = []

    def walk(pos: int, end_pos: int, base: int, depth: int) -> None:
        if depth > 6:
            return
        while pos < end_pos:
            try:
                tag, pos = _decode_varint(view, pos)
                if pos > end_pos:
                    break
                field_num = tag >> 3
                wire_type = tag & 0x7
                if field_num == 0:
                    break

                if wire_type == 0:
                    _, pos = _decode_varint(view, pos)
                elif wire_type == 2:
                    length, val_start = _decode_varint(view, pos)
                    val_end = val_start + length
                    if length < 0 or val_end > end_pos:
                        break
                    if length == 16:
                        prio = (0 if field_num == 1 else 1) + depth
                        iv_scored.append((prio, base + val_start))
                    if length >= 32:
                        db_scored.append((depth, base + val_start))
                    if depth == 0:
                        db_scored.append((10, base + val_end))
                        db_scored.append((11, base + val_end + 1))
                        db_scored.append((12, base + val_end + 2))
                    if length >= 2:
                        walk(val_start, val_end, base, depth + 1)
                    pos = val_end
                elif wire_type == 5:
                    if pos + 4 > end_pos:
                        break
                    pos += 4
                elif wire_type == 1:
                    if pos + 8 > end_pos:
                        break
                    pos += 8
                else:
                    break
            except ValueError:
                break

    for start in probe_starts:
        if start < limit:
            walk(start, limit, 0, 0)

    def rank(items: list[tuple[int, int]], max_end: int) -> list[int]:
        best: dict[int, int] = {}
        for prio, off in items:
            if 0 <= off < max_end and (off not in best or prio < best[off]):
                best[off] = prio
        return [off for off, _ in sorted(best.items(), key=lambda kv: (kv[1], kv[0]))]

    return rank(iv_scored, len(database) - BACK), rank(db_scored, len(database) - BACK - TAG_SIZE)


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


def _is_json_payload(data: bytes) -> bool:
    stripped = data.strip()
    if not stripped or stripped[:1] not in (b"{", b"["):
        return False
    try:
        json.loads(stripped.decode("utf-8"))
        return True
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False


def _payload_kind(payload: bytes) -> str | None:
    if payload.startswith(b"SQLite"):
        return "SQLite"
    if _is_json_payload(payload):
        return "JSON"
    return None


def _format_match(
    iv_offset: int,
    payload_offset: int,
    iv: bytes,
    tag: bytes,
    footer: bytes,
    compressed: bytes,
    payload_bytes: bytes,
    payload_type: str,
) -> str:
    return "\n".join(
        [
            "",
            "=== Crypt15 Match Verified ===",
            f"  IV offset      : {iv_offset} (slice [{iv_offset}:{iv_offset + 16}], hex: {iv.hex()})",
            f"  Payload offset : {payload_offset} (ciphertext [{payload_offset}:-{BACK}])",
            f"  Payload type   : {payload_type}",
            f"  GCM tag        : {tag.hex()} ([-{BACK}:-{BACK + TAG_SIZE}])",
            f"  Footer tail    : {footer.hex()}",
            f"  Compressed hdr : {compressed[:10].hex()} ({compressed[:10]!r})",
            f"  Payload magic  : {payload_bytes[:16]!r}",
            f"  Payload size   : {len(payload_bytes):,} bytes",
            "==============================",
        ]
    )


def _scan_candidate_pairs(
    database: bytes,
    main_key: bytes,
    iv_candidates: list[int],
    db_candidates: list[int],
    tag: bytes,
) -> tuple[int, int, bytes, bytes, str] | None:
    max_cand = max(iv_candidates + db_candidates, default=0)
    sample_end = min(len(database) - BACK, max_cand + 16)
    header_sample = database[:sample_end]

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
                payload = zlib.decompress(compressed)
            except (ValueError, zlib.error):
                continue

            kind = _payload_kind(payload)
            if kind is not None:
                return i, j, compressed, payload, kind

    return None


def _find_crypt15_offsets(
    database: bytes,
    main_key: bytes,
    max_scan: int = MAX_SCAN,
) -> tuple[int, int, bytes, bytes, str] | None:
    tag = database[-BACK : -BACK + TAG_SIZE]
    limit = min(max_scan, len(database) - BACK)

    # Protobuf-first candidate pass
    proto_ivs, proto_dbs = _protobuf_candidates(database, limit)
    if proto_ivs and proto_dbs:
        print(
            f"[*] Trying protobuf candidates first "
            f"(IVs: {proto_ivs}, payloads: {proto_dbs})..."
        )
        match = _scan_candidate_pairs(database, main_key, proto_ivs, proto_dbs, tag)
        if match is not None:
            return match

    # Fallback brute-force scan
    iv_candidates = list(dict.fromkeys([8, 7, *range(limit)]))
    db_candidates = list(dict.fromkeys([135, database[0] + 1, database[0] + 2, *range(limit)]))

    print(
        f"[*] Falling back to brute-force scan "
        f"(IVs: {len(iv_candidates)}, payloads: {len(db_candidates)}, tag_back: {BACK})..."
    )
    return _scan_candidate_pairs(database, main_key, iv_candidates, db_candidates, tag)


def _build_sqlite_payload() -> bytes:
    """Create a real SQLite database in a temporary directory and return its bytes."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "fixture.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
            conn.execute("INSERT INTO messages (body) VALUES ('fixture row 1'), ('fixture row 2')")
            conn.commit()
        finally:
            conn.close()
        return db_path.read_bytes()


def _generate_fixture(output_path: str, max_offset: int = 1024) -> tuple[str, int, int]:
    """Generate a crypt15-like test fixture with random (including large) offsets."""
    main_key = secrets.token_bytes(32)
    iv = secrets.token_bytes(16)
    footer = secrets.token_bytes(16)

    # Allow large offsets (e.g. > 256 or > MAX_SCAN to stress-test bounds)
    max_iv_offset = max(0, max_offset - 17)
    iv_offset = secrets.randbelow(max_iv_offset + 1)
    min_payload_offset = iv_offset + 16
    payload_offset = min_payload_offset + secrets.randbelow(
        max(1, max_offset - min_payload_offset + 1)
    )

    sqlite_payload = _build_sqlite_payload()
    compressed = zlib.compress(sqlite_payload, level=secrets.randbelow(9) + 1)

    cipher = AES.new(main_key, AES.MODE_GCM, iv)
    ciphertext, tag = cipher.encrypt_and_digest(compressed)

    header = bytearray(secrets.token_bytes(payload_offset))
    header[0] = min(255, max(0, payload_offset - 1))  # byte header can't encode > 255
    header[iv_offset : iv_offset + 16] = iv

    fixture = bytes(header) + ciphertext + tag + footer
    Path(output_path).write_bytes(fixture)

    return main_key.hex(), iv_offset, payload_offset


def _resolve_output_path(backup_path: str, output_arg: str) -> Path:
    if output_arg == "":
        name = Path(backup_path).name
        if name.endswith(".crypt15"):
            name = name[: -len(".crypt15")]
        return Path.cwd() / name
    if output_arg.endswith(("/", "\\")):
        raise ValueError("-o/--output must be a file path, not a directory.")
    out_path = Path(output_arg)
    if out_path.is_dir():
        raise ValueError("-o/--output must be a file path, not a directory.")
    if out_path == Path("."):
        name = Path(backup_path).name
        if name.endswith(".crypt15"):
            name = name[: -len(".crypt15")]
        return Path.cwd() / name
    return out_path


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
    parser.add_argument(
        "-o",
        "--output",
        dest="output",
        nargs="?",
        const="",
        default=None,
        help="Write decrypted payload (with -o alone or empty: <backup without .crypt15> in cwd; or specify file path)",
    )
    parser.add_argument(
        "-g",
        "--generate-fixture",
        dest="generate_fixture",
        nargs="?",
        const="db.crypt15",
        default=None,
        metavar="FILE",
        help="Generate a test fixture with random offsets (default: db.crypt15)",
    )
    parser.add_argument(
        "-m",
        "--max-scan",
        dest="max_scan",
        type=int,
        default=MAX_SCAN,
        help=f"Maximum offset to scan during brute-force (default: {MAX_SCAN})",
    )
    args = parser.parse_args(argv)

    if args.generate_fixture is not None:
        return args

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

    if args.generate_fixture is not None:
        hex_key, iv_offset, payload_offset = _generate_fixture(args.generate_fixture)
        cmd = [Path(sys.executable).name, sys.argv[0], "-b", args.generate_fixture, "-k", hex_key]
        print(f"[+] Generated fixture: {args.generate_fixture} (IV={iv_offset}, payload={payload_offset})")
        print(f"[*] Test command: {shlex.join(cmd)}")
        return 0

    try:
        output_path = (
            _resolve_output_path(args.backup or "wa.db.crypt15", args.output)
            if args.output is not None
            else None
        )
        main_key = _load_main_key(args.key)
    except ValueError as exc:
        parser.error(str(exc))

    with open(args.backup, "rb") as db_file:
        database = db_file.read()

    if len(database) < BACK + TAG_SIZE:
        print("[!] Error: File too short for footer and GCM tag.")
        return 1

    match = _find_crypt15_offsets(database, main_key, args.max_scan)
    if match is None:
        print(f"[!] Not found within MAX_SCAN={args.max_scan}. Try increasing -m/--max-scan.")
        return 1

    iv_offset, payload_offset, compressed, payload, payload_type = match
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(payload)
    print(
        _format_match(
            iv_offset=iv_offset,
            payload_offset=payload_offset,
            iv=database[iv_offset : iv_offset + 16],
            tag=database[-BACK : -BACK + TAG_SIZE],
            footer=database[-16:],
            compressed=compressed,
            payload_bytes=payload,
            payload_type=payload_type,
        )
    )
    if output_path is not None:
        print(f"[+] Decrypted payload written to: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())