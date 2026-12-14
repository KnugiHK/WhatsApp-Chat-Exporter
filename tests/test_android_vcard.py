import logging
import sqlite3

import pytest

from Whatsapp_Chat_Exporter.android_handler import vcard
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device

# Minimal subset of the new msgstore.db schema used by the vCard queries.
# There is no messages_vcards table, so vcard() falls back to _execute_vcard_query_legacy().
SCHEMA = """
CREATE TABLE jid (_id INTEGER PRIMARY KEY, raw_string TEXT);
CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, hidden INTEGER DEFAULT 0);
CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, sender_jid_row_id INTEGER,
                      text_data TEXT, timestamp INTEGER, broadcast INTEGER DEFAULT 0);
CREATE TABLE message_vcard (message_row_id INTEGER, vcard TEXT);
"""
JID_MAP_SCHEMA = "CREATE TABLE jid_map (lid_row_id INTEGER, jid_row_id INTEGER, sort_id INTEGER);"

PN_JID = "15550001111@s.whatsapp.net"          # phone number JID behind a mapped LID
OTHER_PN_JID = "15550002222@s.whatsapp.net"    # ordinary phone number chat
UNMAPPED_LID = "33333333333333@lid"            # LID with no jid_map entry
VCARD = "BEGIN:VCARD\nVERSION:3.0\nFN:Test\nEND:VCARD"


def _db(with_jid_map):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO jid VALUES (?, ?)", [
        (1, "11111111111111@lid"),  # 1:1 chat stored under a LID ...
        (2, PN_JID),                # ... whose phone number is this
        (3, OTHER_PN_JID),
        (4, UNMAPPED_LID),
    ])
    db.executemany("INSERT INTO chat (_id, jid_row_id) VALUES (?, ?)", [(10, 1), (11, 3), (12, 4)])
    db.executemany("INSERT INTO message (_id, chat_row_id, text_data, timestamp) VALUES (?, ?, ?, ?)", [
        (100, 10, "Card in LID chat", 1700000000000),
        (101, 11, "Card in phone chat", 1700000000000),
        (102, 12, "Card in unmapped LID chat", 1700000000000),
    ])
    db.executemany("INSERT INTO message_vcard VALUES (?, ?)", [(100, VCARD), (101, VCARD), (102, VCARD)])
    if with_jid_map:
        db.executescript(JID_MAP_SCHEMA)
        db.execute("INSERT INTO jid_map VALUES (1, 2, 0)")
    return db


def _collection(jid_map_exists, chats):
    """Chats keyed the way the message query keys them (phone number JID when jid_map resolves a LID)."""
    data = ChatCollection()
    data.set_system("jid_map_exists", jid_map_exists)
    for chat_jid, message_id in chats:
        chat = data.add_chat(chat_jid, ChatStore(Device.ANDROID))
        chat.add_message(message_id, Message(from_me=False, timestamp=1700000000,
                                             time=1700000000, key_id=message_id))
    return data


def _run(db, data, tmp_path):
    vcard(db, data, str(tmp_path), None, (None, None), True)


def test_vcard_in_lid_chat_is_attached_to_phone_number_chat(tmp_path):
    db = _db(with_jid_map=True)
    data = _collection(True, [(PN_JID, 100), (OTHER_PN_JID, 101)])
    _run(db, data, tmp_path)
    message = data.get_chat(PN_JID).get_message(100)
    assert message.mime == "text/x-vcard"
    assert message.meta is True
    assert "vCard" in str(message.data)
    assert (tmp_path / "vCards" / "CardinLIDchat.vcf").is_file()


def test_vcard_in_phone_number_chat_unchanged(tmp_path):
    db = _db(with_jid_map=True)
    data = _collection(True, [(PN_JID, 100), (OTHER_PN_JID, 101)])
    _run(db, data, tmp_path)
    assert data.get_chat(OTHER_PN_JID).get_message(101).mime == "text/x-vcard"
    assert (tmp_path / "vCards" / "Cardinphonechat.vcf").is_file()


def test_vcard_in_unmapped_lid_chat_is_skipped_with_warning(tmp_path, caplog):
    db = _db(with_jid_map=True)
    data = _collection(True, [(PN_JID, 100), (OTHER_PN_JID, 101)])  # no chat for UNMAPPED_LID
    with caplog.at_level(logging.WARNING):
        _run(db, data, tmp_path)
    assert any(UNMAPPED_LID in r.getMessage() for r in caplog.records)
    # the other vCards are still processed
    assert data.get_chat(PN_JID).get_message(100).mime == "text/x-vcard"
    assert data.get_chat(OTHER_PN_JID).get_message(101).mime == "text/x-vcard"


def test_vcard_whose_message_is_missing_is_skipped(tmp_path, caplog):
    db = _db(with_jid_map=True)
    data = _collection(True, [(PN_JID, 999), (OTHER_PN_JID, 101)])  # message 100 not in its chat
    with caplog.at_level(logging.WARNING):
        _run(db, data, tmp_path)
    assert any("100" in r.getMessage() for r in caplog.records)
    assert data.get_chat(OTHER_PN_JID).get_message(101).mime == "text/x-vcard"


def test_database_without_jid_map_unchanged(tmp_path):
    # Without jid_map, chats are keyed by their raw JIDs (LIDs included), as before.
    db = _db(with_jid_map=False)
    data = _collection(False, [("11111111111111@lid", 100), (OTHER_PN_JID, 101), (UNMAPPED_LID, 102)])
    _run(db, data, tmp_path)
    for jid, message_id in (("11111111111111@lid", 100), (OTHER_PN_JID, 101), (UNMAPPED_LID, 102)):
        assert data.get_chat(jid).get_message(message_id).mime == "text/x-vcard"
    assert (tmp_path / "vCards" / "CardinLIDchat.vcf").is_file()


LEGACY_SCHEMA = """
CREATE TABLE messages (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, media_name TEXT,
                       timestamp INTEGER, needs_push INTEGER DEFAULT 0, remote_resource TEXT);
CREATE TABLE messages_vcards (message_row_id INTEGER, vcard TEXT);
"""


def _dual_schema_db(*, populate_modern_messages, modern_sentinel_only=False, vcard_table="messages_vcards"):
    """Build a DB containing both modern (message/message_vcard) and legacy (messages/messages_vcards) tables."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.executescript(LEGACY_SCHEMA)

    db.execute("INSERT INTO jid VALUES (?, ?)", (1, OTHER_PN_JID))
    db.execute("INSERT INTO chat (_id, jid_row_id) VALUES (?, ?)", (10, 1))

    if populate_modern_messages:
        db.execute(
            "INSERT INTO message (_id, chat_row_id, text_data, timestamp) VALUES (?, ?, ?, ?)",
            (200, 10, "Modern card", 1700000000000),
        )
    elif modern_sentinel_only:
        db.execute(
            "INSERT INTO message (_id, chat_row_id, text_data, timestamp) VALUES (?, ?, ?, ?)",
            (1, -1, None, 0),
        )

    db.execute(
        "INSERT INTO messages (_id, key_remote_jid, media_name, timestamp) VALUES (?, ?, ?, ?)",
        (200, OTHER_PN_JID, "Legacy card", 1700000000000),
    )

    if vcard_table is not None:
        db.execute(f"INSERT INTO {vcard_table} VALUES (?, ?)", (200, VCARD))

    return db


def test_empty_message_table_falls_back_to_legacy_query(tmp_path):
    db = _dual_schema_db(populate_modern_messages=False, vcard_table="messages_vcards")
    data = _collection(False, [(OTHER_PN_JID, 200)])
    _run(db, data, tmp_path)
    message = data.get_chat(OTHER_PN_JID).get_message(200)
    assert message.mime == "text/x-vcard"
    assert message.meta is True


def test_sentinel_only_message_table_falls_back_to_legacy_query(tmp_path):
    db = _dual_schema_db(
        populate_modern_messages=False,
        modern_sentinel_only=True,
        vcard_table="messages_vcards",
    )
    data = _collection(False, [(OTHER_PN_JID, 200)])
    _run(db, data, tmp_path)
    assert data.get_chat(OTHER_PN_JID).get_message(200).mime == "text/x-vcard"


def test_modern_query_falls_back_to_populated_messages_vcards_table(tmp_path):
    # Modern `message` table is populated, but vCards live in `messages_vcards` while `message_vcard` is empty.
    db = _dual_schema_db(populate_modern_messages=True, vcard_table="messages_vcards")
    data = _collection(False, [(OTHER_PN_JID, 200)])
    _run(db, data, tmp_path)
    assert data.get_chat(OTHER_PN_JID).get_message(200).mime == "text/x-vcard"


def test_legacy_query_falls_back_to_populated_message_vcard_table(tmp_path):
    # Legacy `messages` table is used (modern `message` is empty), but vCards live in `message_vcard`.
    db = _dual_schema_db(populate_modern_messages=False, vcard_table="message_vcard")
    data = _collection(False, [(OTHER_PN_JID, 200)])
    _run(db, data, tmp_path)
    assert data.get_chat(OTHER_PN_JID).get_message(200).mime == "text/x-vcard"


def test_missing_vcard_tables_raises_value_error(tmp_path):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, hidden INTEGER DEFAULT 0);
        CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, sender_jid_row_id INTEGER,
                              text_data TEXT, timestamp INTEGER, broadcast INTEGER DEFAULT 0);
    """)
    db.execute("INSERT INTO message (_id, chat_row_id, text_data, timestamp) VALUES (1, 10, 'x', 1700000000000)")
    data = _collection(False, [(OTHER_PN_JID, 1)])
    with pytest.raises(ValueError, match="No vCard table found"):
        _run(db, data, tmp_path)
