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


def test_vcard_in_phone_number_chat_unchanged(tmp_path):
    db = _db(with_jid_map=True)
    data = _collection(True, [(PN_JID, 100), (OTHER_PN_JID, 101)])
    _run(db, data, tmp_path)
    assert data.get_chat(OTHER_PN_JID).get_message(101).mime == "text/x-vcard"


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
