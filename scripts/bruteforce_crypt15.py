import hmac
import javaobj
import zlib
from Crypto.Cipher import AES
from hashlib import sha256
from sys import exit

TAG_SIZE = 16
BACK = 32  # 16-byte GCM tag + 16-byte trailing footer
MAX_SCAN = 512


def _generate_hmac_of_hmac(key_stream):
    key = hmac.new(
        hmac.new(
            b'\x00' * 32,
            key_stream,
            sha256
        ).digest(),
        b"backup encryption\x01",
        sha256
    )
    return key.digest(), key_stream


def _extract_encrypted_key(keyfile):
    key_stream = b"".join(
        byte.to_bytes(1, "big", signed=True) for byte in javaobj.loads(keyfile)
    )
    return _generate_hmac_of_hmac(key_stream)


def _has_zlib_header(data: bytes) -> bool:
    return len(data) >= 2 and (((data[0] << 8) + data[1]) % 31 == 0)


if __name__ == "__main__":
    key = open("encrypted_backup.key", "rb").read()
    database = open("wa.db.crypt15", "rb").read()
    main_key, hex_key = _extract_encrypted_key(key)

    if len(database) < BACK + TAG_SIZE:
        print("[!] Error: File too short for footer and GCM tag.")
        exit(1)

    tag = database[-BACK : -BACK + TAG_SIZE]
    limit = min(MAX_SCAN, len(database) - BACK)

    iv_candidates = list(dict.fromkeys([8, 7] + list(range(limit))))
    db_candidates = list(dict.fromkeys([135, database[0] + 1, database[0] + 2] + list(range(limit))))
    header_sample = database[: min(len(database), max(iv_candidates + db_candidates) + 16)]

    print(f"[*] Scanning crypt15 offsets (IVs: {len(iv_candidates)}, payloads: {len(db_candidates)}, tag_back: {BACK})...")

    for i in iv_candidates:
        iv = database[i : i + 16]
        if len(iv) < 16:
            continue
        for j in db_candidates:
            if j + 2 > len(header_sample):
                continue
            cipher = AES.new(main_key, AES.MODE_GCM, iv)
            if not _has_zlib_header(cipher.decrypt(header_sample[j : j + 2])):
                continue

            db_ciphertext = database[j:-BACK]
            if not db_ciphertext:
                continue

            cipher = AES.new(main_key, AES.MODE_GCM, iv)
            try:
                db_compressed = cipher.decrypt_and_verify(db_ciphertext, tag)
                db = zlib.decompress(db_compressed)
            except (ValueError, zlib.error):
                continue

            if db[0:6] == b"SQLite":
                print(
                    "\n"
                    "=== Crypt15 Match Verified ===\n"
                    f"  IV offset      : {i} (slice [{i}:{i + 16}], hex: {iv.hex()})\n"
                    f"  Payload offset : {j} (ciphertext [{j}:-{BACK}])\n"
                    f"  GCM tag        : {tag.hex()} ([-{BACK}:-{BACK + TAG_SIZE}])\n"
                    f"  Footer tail    : {database[-16:].hex()}\n"
                    f"  Compressed hdr : {db_compressed[:10].hex()} ({db_compressed[:10]!r})\n"
                    f"  SQLite magic   : {db[:16]!r}\n"
                    f"  SQLite size    : {len(db):,} bytes\n"
                    "=============================="
                )
                exit()

    print(f"[!] Not found within MAX_SCAN={MAX_SCAN}. Try increasing MAX_SCAN.")