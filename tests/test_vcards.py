import logging
import sqlite3
import pytest
from Whatsapp_Chat_Exporter.android_handler import vcard
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device

import os
from Whatsapp_Chat_Exporter.vcards_contacts import (
    ContactsFromVCards, get_vcard_value, normalize_number, read_vcards_file
)

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
import pytest
from Whatsapp_Chat_Exporter import android_handler, ios_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message

import subprocess
import unittest
import tempfile
import os
from unittest.mock import patch
from scripts.brazilian_number_processing import process_phone_number, process_vcard


# Android vCard handling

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


@pytest.mark.parametrize("filter_chat, expected", [
    ((None, ["15550003333"]), {"Mine.vcf"}),
    ((["15550003333"], None), {"Theirs.vcf"}),
])
def test_legacy_query_filters_group_vcards_by_sender(tmp_path, filter_chat, expected):
    db = _dual_schema_db(populate_modern_messages=False, vcard_table=None)
    db.execute("ALTER TABLE jid ADD COLUMN type INTEGER DEFAULT 0")
    db.execute("INSERT INTO jid VALUES (2, '123-456@g.us', 1)")
    db.execute("INSERT INTO chat (_id, jid_row_id) VALUES (20, 2)")
    # The sender has no row in jid.
    db.executemany(
        "INSERT INTO messages (_id, key_remote_jid, media_name, timestamp, remote_resource) VALUES (?, ?, ?, ?, ?)", [
            (300, "123-456@g.us", "Theirs", 1700000000000, "15550003333@s.whatsapp.net"),
            (301, "123-456@g.us", "Mine", 1700000000000, None),
        ])
    db.executemany("INSERT INTO messages_vcards VALUES (?, ?)", [(300, VCARD), (301, VCARD)])
    vcard(db, _collection(False, []), str(tmp_path), None, filter_chat, True)
    assert {file.name for file in (tmp_path / "vCards").iterdir()} == expected


def test_modern_query_filters_vcards_by_the_phone_number_of_a_lid_sender(tmp_path):
    db = _db(with_jid_map=True)
    db.execute("INSERT INTO jid VALUES (5, 'status@broadcast')")
    db.execute("INSERT INTO chat (_id, jid_row_id) VALUES (13, 5)")
    db.execute("INSERT INTO message (_id, chat_row_id, sender_jid_row_id, text_data, timestamp) "
               "VALUES (103, 13, 1, 'Card in status', 1700000000000)")
    db.execute("INSERT INTO message_vcard VALUES (103, ?)", (VCARD,))
    vcard(db, _collection(True, []), str(tmp_path), None, (None, ["15550001111"]), True)
    assert {file.name for file in (tmp_path / "vCards").iterdir()} == {
        "Cardinphonechat.vcf", "CardinunmappedLIDchat.vcf"}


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

# vCard contacts

# from contacts_names_from_vcards import readVCardsFile



def test_readVCardsFile():
    data_dir = os.path.join(os.path.dirname(__file__), "data")
    data = read_vcards_file(os.path.join(data_dir, "contacts.vcf"), "852")
    if data:  
        print("Found Names")
        print("-----------------------")
        for count, contact_tuple in enumerate(data, start=1):
            # The name is the second element of the tuple (at index 1)
            name = contact_tuple[1]
            
            # Print the count and the name
            print(f"{count}. {name}")
        print(data)
    assert len(data) == 8
    # Test simple contact name
    assert data[0][1] == "Sample Contact"
    # Test complex name
    assert data[1][1] == "Yard Lawn Guy, Jose Lopez"
    # Test name with emoji
    assert data[2][1] == "John Butler 🌟💫🌟"
    # Test note with multi-line encoding
    assert data[3][1] == "Airline Contact #'s"
    # Test address with multi-line encoding
    assert data[4][1] == "James Peacock Elementary"
    # Test business entry using ORG but not F/FN
    assert data[5][1] == "AAA Car Service"
    # Test grouped entry
    assert data[6][1] == "Racing Team (1)"
    assert data[7][1] == "Racing Team (2)"


def test_multiple_numbers_keep_vcard_order(tmp_path):
    numbers = [f"+852 9123 450{i}" for i in range(8)]
    tel_lines = [f"TEL;TYPE=CELL:{number}" for number in numbers]
    # A repeated number is only counted once
    tel_lines.insert(3, tel_lines[0])
    vcf_file = tmp_path / "contacts.vcf"
    vcf_file.write_text("\n".join([
        "BEGIN:VCARD", "VERSION:3.0", "FN:Alice", *tel_lines, "END:VCARD", "",
    ]), encoding="utf-8")

    assert read_vcards_file(str(vcf_file), "852") == [
        (f"8529123450{i}", f"Alice ({i + 1})") for i in range(8)
    ]


def test_same_number_in_several_vcards_is_one_chat(tmp_path):
    vcf = tmp_path / "contacts.vcf"
    vcf.write_text(
        "BEGIN:VCARD\nFN:Alice\nTEL:+15550001111\nEND:VCARD\n"
        "BEGIN:VCARD\nFN:Alice Work\nTEL:+15550001111\nEND:VCARD\n",
        encoding="utf-8")
    contacts = ContactsFromVCards()
    contacts.load_vcf_file(str(vcf), "1")
    data = ChatCollection()
    contacts.enrich_from_vcards(data)
    assert {jid: chat.name for jid, chat in data.items()} == {"15550001111@s.whatsapp.net": "Alice"}


def test_grouping_mechanism():
    no_group_vcf = """
BEGIN:VCARD
VERSION:2.1
TEL;CELL:7777777778
TEL;CELL:7777777779
TEL;CELL:7777777780
ORG:Racing Team
END:VCARD"""
    group_vcf = """
BEGIN:VCARD
VERSION:2.1
item1.TEL;CELL:7777777778
item2.TEL;CELL:7777777779
item3.TEL;CELL:7777777780
ORG:Racing Team
END:VCARD"""
    assert get_vcard_value(no_group_vcf, "TEL") == ["7777777778", "7777777779", "7777777780"]
    assert get_vcard_value(group_vcf, "TEL") == ["7777777778", "7777777779", "7777777780"]
    


@pytest.mark.parametrize("version, lines, expected", [
    # Long lines are folded: the next line starts with a space or a tab
    ("3.0", ["FN:Александра Константиновна Рождественс", " кая-Преображенская"],
     "Александра Константиновна Рождественская-Преображенская"),
    ("3.0", ["FN:Alexandra Constan", "\ttina Smith"], "Alexandra Constantina Smith"),
    ("3.0", ["FN:John ", " Smith"], "John Smith"),
    ("3.0", ["FN:John", "  Smith"], "John Smith"),
    ("3.0", ["item1.ORG:Acme", "  Dental", "  Berlin"], "Acme Dental Berlin"),
    # The rest of another folded property is not a property of its own
    ("3.0", ["NOTE:Her old name was", " FN: Wrong", " TEL:5550199", "FN:Right"], "Right"),
    # A line break after "=" belongs to quoted-printable, not to folding
    ("2.1", ["FN;ENCODING=QUOTED-PRINTABLE:=4A=6F=", "=68=6E"], "John"),
    ("2.1", ["FN;ENCODING=QUOTED-PRINTABLE:Jo=", " =68=6E"], "John"),
])
def test_folded_lines(tmp_path, version, lines, expected):
    vcf = tmp_path / "contacts.vcf"
    vcf.write_text("\n".join([
        "BEGIN:VCARD", f"VERSION:{version}", *lines, "TEL;TYPE=CELL:+15550100", "END:VCARD", "",
    ]), encoding="utf-8")
    assert read_vcards_file(str(vcf), "1") == [("15550100", expected)]


@pytest.mark.parametrize("name_line, expected", [
    ("FN:John Smith\\, Jr.", "John Smith, Jr."),
    ("N:Smith\\, Jr.;John", "Smith, Jr. John"),
    ("ORG:Acme\\, Inc.;Sales", "Acme, Inc. Sales"),
    ("FN:Tom\\; Jerry", "Tom; Jerry"),
    ("FN:Back\\\\slash", "Back\\slash"),
    ("N:Ends with backslash\\\\;John", "Ends with backslash\\ John"),
    ("FN:Two\\nlines", "Two lines"),
    ("FN;ENCODING=QUOTED-PRINTABLE:Caf=C3=A9\\; Bar", "Caf\u00e9; Bar"),
    ("FN:AC\\DC", "AC\\DC"),
])
def test_escaped_characters_in_names(tmp_path, name_line, expected):
    vcf = tmp_path / "contacts.vcf"
    vcf.write_text(
        f"BEGIN:VCARD\nVERSION:3.0\n{name_line}\nTEL;TYPE=CELL:+15550100\nEND:VCARD\n",
        encoding="utf-8",
    )
    assert read_vcards_file(str(vcf), "1") == [("15550100", expected)]


@pytest.mark.parametrize("name_lines, expected", [
    # Android writes empty N and FN lines for a contact that only has a company
    (["N:", "FN:", "ORG:Acme Dental"], [("15550100", "Acme Dental")]),
    (["N:;;;;", "FN:", "ORG:Acme Dental"], [("15550100", "Acme Dental")]),
    (["N:;;;;", "ORG:Acme Dental"], [("15550100", "Acme Dental")]),
    (["FN:", "N:Smith;John"], [("15550100", "Smith John")]),
    (["N:;;;;", "FN:"], []),
])
def test_blank_name_fields_are_skipped(tmp_path, name_lines, expected):
    vcf = tmp_path / "contacts.vcf"
    vcf.write_text("\n".join([
        "BEGIN:VCARD", "VERSION:3.0", *name_lines, "TEL;TYPE=CELL:+15550100", "END:VCARD", "",
    ]), encoding="utf-8")
    assert read_vcards_file(str(vcf), "1") == expected


def test_create_number_to_name_dicts():
    pass


def test_fuzzy_match_numbers():
    pass


def test_normalize_number():
    assert normalize_number('0531234567', '1') == '1531234567'
    assert normalize_number('001531234567', '2') == '1531234567'
    assert normalize_number('+1531234567', '34') == '1531234567'
    assert normalize_number('053(123)4567', '34') == '34531234567'
    assert normalize_number('0531-234-567', '58') == '58531234567'


@pytest.mark.parametrize("number, expected", [
    ("+44 (0)20 7946 0958", "442079460958"),
    ("+44(0)20 7946 0958", "442079460958"),
    ("0044 (0)20 7946 0958", "442079460958"),
    ("(+44) (0)20 7946 0958", "442079460958"),
    ("+49-(0)-151-23456789", "4915123456789"),
    # Spacing/punctuation inside the dialing prefix or country code
    ("+4 4 (0)20 7946 0958", "442079460958"),
    ("0 0 44 (0)20 7946 0958", "442079460958"),
    ("+3 9 (0)6 1234 5678", "390612345678"),
    # The zero is part of the number for these country codes
    ("+39 (0)6 1234 5678", "390612345678"),
    ("+39 06 1234 5678", "390612345678"),
    ("+225 (0)7 12 34 56 78", "2250712345678"),
    ("+226 (0)1 23 45 67", "22601234567"),
    ("+229 (0)1 95 12 34 56", "2290195123456"),
    ("+242 (0)6 123 4567", "242061234567"),
    ("+378 (0)549 886377", "3780549886377"),
    ("+881 (0)12 345 678", "881012345678"),
    ("+992 (0)1 234 5678", "992012345678"),
    # Not a zero right after the country code
    ("+55 (11) 91234-5678", "5511912345678"),
    ("+44 20 (0)7946 0958", "4420079460958"),
    ("020 (0)7946 0958", "4420079460958"),
])
def test_normalize_number_with_optional_trunk_zero(number, expected):
    assert normalize_number(number, "44") == expected


def test_enrich_finds_chat_of_number_with_optional_trunk_zero(tmp_path):
    vcf = tmp_path / "contacts.vcf"
    vcf.write_text("\n".join([
        "BEGIN:VCARD", "VERSION:3.0", "FN:Jane", "TEL:+44 (0)20 7946 0958", "END:VCARD", "",
    ]), encoding="utf-8")
    chats = ChatCollection()
    chats.add_chat("442079460958@s.whatsapp.net", ChatStore(Device.ANDROID))
    contacts = ContactsFromVCards()
    contacts.load_vcf_file(str(vcf), "44")
    contacts.enrich_from_vcards(chats)
    assert {jid: chat.name for jid, chat in chats.items()} == {
        "442079460958@s.whatsapp.net": "Jane"}


# vCard collisions

# vCard collision and deduplication tests for both iOS and Android.




@dataclass
class VCardHarness:
    platform: str
    store: ChatCollection
    msgs: dict[int, Message]
    process: Callable[[int, str, str | None], None]


def _make_store(platform: str, jid: str, msg_ids: list[int]) -> tuple[ChatCollection, dict[int, Message]]:
    store = ChatCollection()
    chat = ChatStore(platform, "Test Chat")
    msgs = {}
    for mid in msg_ids:
        msg = Message(from_me=True, timestamp=1700000000 + mid, time="12:00", key_id=f"k{mid}")
        chat.add_message(mid, msg)
        msgs[mid] = msg
    store.add_chat(jid, chat)
    return store, msgs


def _extract_all_hrefs(markup_val) -> list[str]:
    return re.findall(r'href="([^"]+)"', str(markup_val))


def _extract_href(markup_val) -> str:
    hrefs = _extract_all_hrefs(markup_val)
    assert len(hrefs) == 1
    return hrefs[0]


@pytest.fixture(params=["android", "ios"])
def harness(request, tmp_path: Path):
    jid = "123@s.whatsapp.net"
    vcard_dir = tmp_path / "vCards"
    vcard_dir.mkdir()

    def build(msg_ids: list[int]) -> VCardHarness:
        store, msgs = _make_store(request.param, jid, msg_ids)

        if request.param == "android":
            def process(mid: int, vcard: str, name: str | None = "Alice") -> None:
                android_handler._process_vcard_row(
                    {
                        "message_row_id": mid,
                        "key_remote_jid": jid,
                        "vcard": vcard,
                        "media_name": name,
                    },
                    str(vcard_dir),
                    store,
                    str(tmp_path),
                )
        else:
            def process(mid: int, vcard: str, name: str | None = "Alice") -> None:
                ios_handler.process_vcard_item(
                    {
                        "ZMESSAGE": mid,
                        "ZCONTACTJID": jid,
                        "ZVCARDSTRING": vcard,
                        "ZVCARDNAME": name,
                    },
                    str(vcard_dir),
                    store,
                    str(tmp_path),
                )

        return VCardHarness(request.param, store, msgs, process), vcard_dir

    return build


# --- Shared Android + iOS test cases ---


@pytest.mark.parametrize(
    "name1,name2",
    [("Alice", "Alice"), ("Sam", "Sam 🌻")],
    ids=["identical_name", "colliding_sanitized_name"],
)
def test_different_vcards_with_colliding_names_keep_separate_files(harness, name1, name2):
    h, vcard_dir = harness([1, 2])

    h.process(1, "BEGIN:VCARD\nFN:Sam One\nTEL:111\nEND:VCARD", name1)
    h.process(2, "BEGIN:VCARD\nFN:Sam Two\nTEL:222\nEND:VCARD", name2)

    # The links are relative to the media folder, the parent of vCards
    href1 = vcard_dir.parent / _extract_href(h.msgs[1].data)
    href2 = vcard_dir.parent / _extract_href(h.msgs[2].data)
    assert href1 != href2
    assert "TEL:111" in href1.read_text(encoding="utf-8")
    assert "TEL:222" in href2.read_text(encoding="utf-8")


def test_identical_vcard_reuses_its_file(harness):
    h, vcard_dir = harness([1, 2])
    card = "BEGIN:VCARD\nFN:Alice\nEND:VCARD"

    h.process(1, card, "Alice")
    h.process(2, card, "Alice")

    files = list(vcard_dir.glob("*.vcf"))
    assert [f.name for f in files] == ["Alice.vcf"]
    assert files[0].read_text(encoding="utf-8") == card
    assert _extract_href(h.msgs[1].data) == _extract_href(h.msgs[2].data)


def test_identical_crlf_vcard_reuses_its_file(harness):
    h, vcard_dir = harness([1, 2])
    card = "BEGIN:VCARD\r\nFN:Alice\r\nEND:VCARD\r\n"

    h.process(1, card, "Alice")
    h.process(2, card, "Alice")

    files = list(vcard_dir.glob("*.vcf"))
    assert [f.name for f in files] == ["Alice.vcf"]
    assert files[0].read_bytes() == card.encode("utf-8")
    assert _extract_href(h.msgs[1].data) == _extract_href(h.msgs[2].data)


def test_message_with_several_vcards_links_all_of_them(harness):
    h, _ = harness([1])

    h.process(1, "BEGIN:VCARD\nFN:Alice\nEND:VCARD", "Alice")
    h.process(1, "BEGIN:VCARD\nFN:Bob\nEND:VCARD", "Bob")

    rendered = str(h.msgs[1].data)
    hrefs = [Path(p).name for p in _extract_all_hrefs(rendered)]
    assert rendered.startswith("This media include the following vCard file(s):<br>")
    assert hrefs == ["Alice.vcf", "Bob.vcf"]
    assert rendered.count("<br>") == 2


def test_missing_vcard_name_falls_back_to_default_filename(harness):
    h, vcard_dir = harness([1])

    h.process(1, "BEGIN:VCARD\nFN:Unnamed\nEND:VCARD", None)

    href = vcard_dir.parent / _extract_href(h.msgs[1].data)
    assert href.exists()
    assert href.suffix == ".vcf"


# --- Platform-specific edge cases ---


def test_ios_identical_vcard_with_case_variant_name_reuses_disk_filename(tmp_path: Path):
    jid = "123@s.whatsapp.net"
    vcard_dir = tmp_path / "vCards"
    vcard_dir.mkdir()
    store, msgs = _make_store("ios", jid, [1, 2])
    card = "BEGIN:VCARD\nFN:Jo Bloggs\nTEL:999\nEND:VCARD"

    ios_handler.process_vcard_item(
        {"ZVCARDNAME": "JO BLOGGS", "ZVCARDSTRING": card, "ZCONTACTJID": jid, "ZMESSAGE": 1},
        str(vcard_dir),
        store,
        str(tmp_path),
    )
    ios_handler.process_vcard_item(
        {"ZVCARDNAME": "Jo Bloggs", "ZVCARDSTRING": card, "ZCONTACTJID": jid, "ZMESSAGE": 2},
        str(vcard_dir),
        store,
        str(tmp_path),
    )

    href1 = Path(_extract_href(msgs[1].data)).name
    href2 = Path(_extract_href(msgs[2].data)).name
    disk_files = [p.name for p in vcard_dir.iterdir()]
    assert href1 in disk_files
    assert href2 in disk_files


def test_android_preexisting_vcard_data_preserves_content_and_appends_link(tmp_path: Path):
    jid = "123@s.whatsapp.net"
    store, msgs = _make_store("android", jid, [1])
    msgs[1].mime = "text/x-vcard"
    msgs[1].data = "Existing contact text"

    android_handler._process_vcard_row(
        {
            "message_row_id": 1,
            "key_remote_jid": jid,
            "vcard": "BEGIN:VCARD a",
            "media_name": "Alice",
        },
        str(tmp_path),
        store,
        str(tmp_path),
    )

    result = str(msgs[1].data)
    assert result.startswith("Existing contact text<br>")
    assert "Alice.vcf" in result
    assert "This media include the following vCard file(s):" not in result

# Brazilian number processing

class TestVCardProcessor(unittest.TestCase):

    def test_process_phone_number(self):
        """Test the process_phone_number function with various inputs."""

        # Test cases for 9-digit subscriber numbers
        test_cases_9_digit = [
            # Standard 11-digit number (2 area + 9 subscriber)
            ("27912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With country code prefix
            ("5527912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With plus in country code
            ("+5527912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With spaces and formatting
            ("+55 27 9 1234-5678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With trunk zero
            ("027912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With country code and trunk zero
            ("+55027912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With extra digits at the beginning (should use last 11)
            ("99927912345678", "+55 27 91234-5678", "+55 27 1234-5678"),
            # With extra non-digit characters
            ("+55-27-9.1234_5678", "+55 27 91234-5678", "+55 27 1234-5678"),
        ]

        # Test cases for 8-digit subscriber numbers
        test_cases_8_digit = [
            # Standard 10-digit number (2 area + 8 subscriber)
            ("2712345678", "+55 27 1234-5678", None),
            # With country code prefix
            ("552712345678", "+55 27 1234-5678", None),
            # With plus in country code
            ("+552712345678", "+55 27 1234-5678", None),
            # With spaces and formatting
            ("+55 27 1234-5678", "+55 27 1234-5678", None),
            # With trunk zero
            ("02712345678", "+55 27 1234-5678", None),
            # With country code and trunk zero
            ("+55 0 27 1234-5678", "+55 27 1234-5678", None),
        ]

        # Edge cases
        edge_cases = [
            # Too few digits
            ("271234567", None, None),
            # Empty string
            ("", None, None),
            # Non-numeric characters only
            ("abc-def+ghi", None, None),
            # Single digit
            ("1", None, None),
            # Unusual formatting but valid number
            ("(+55) [27] 9.1234_5678", "+55 27 91234-5678", "+55 27 1234-5678"),
        ]

        # Run tests for all cases
        all_cases = test_cases_9_digit + test_cases_8_digit + edge_cases

        for raw_phone, expected_orig, expected_mod in all_cases:
            with self.subTest(raw_phone=raw_phone):
                orig, mod = process_phone_number(raw_phone)
                self.assertEqual(orig, expected_orig)
                self.assertEqual(mod, expected_mod)

    def test_process_vcard(self):
        """Test the process_vcard function with various VCARD formats."""

        # Test case 1: Standard TEL entries
        vcard1 = """BEGIN:VCARD
VERSION:3.0
N:Doe;John;;;
FN:John Doe
TEL:+5527912345678
TEL:+552712345678
END:VCARD
"""
        expected1 = """BEGIN:VCARD
VERSION:3.0
N:Doe;John;;;
FN:John Doe
TEL;TYPE=CELL:+55 27 91234-5678
TEL;TYPE=CELL:+55 27 1234-5678
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
"""

        # Test case 2: TEL entries with TYPE attributes
        vcard2 = """BEGIN:VCARD
VERSION:3.0
N:Smith;Jane;;;
FN:Jane Smith
TEL;TYPE=CELL:+5527912345678
TEL;TYPE=HOME:+552712345678
END:VCARD
"""
        expected2 = """BEGIN:VCARD
VERSION:3.0
N:Smith;Jane;;;
FN:Jane Smith
TEL;TYPE=CELL:+55 27 91234-5678
TEL;TYPE=CELL:+55 27 1234-5678
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
"""

        # Test case 3: Complex TEL entries with prefixes
        vcard3 = """BEGIN:VCARD
VERSION:3.0
N:Brown;Robert;;;
FN:Robert Brown
item1.TEL:+5527912345678
item2.TEL;TYPE=CELL:+552712345678
END:VCARD
"""
        expected3 = """BEGIN:VCARD
VERSION:3.0
N:Brown;Robert;;;
FN:Robert Brown
TEL;TYPE=CELL:+55 27 91234-5678
TEL;TYPE=CELL:+55 27 1234-5678
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
"""

        # Test case 4: Mixed valid and invalid phone numbers
        vcard4 = """BEGIN:VCARD
VERSION:3.0
N:White;Alice;;;
FN:Alice White
TEL:123
TEL:+5527912345678
END:VCARD
"""
        expected4 = """BEGIN:VCARD
VERSION:3.0
N:White;Alice;;;
FN:Alice White
TEL:123
TEL;TYPE=CELL:+55 27 91234-5678
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
"""

        # Test case 5: Multiple contacts with different formats
        vcard5 = """BEGIN:VCARD
VERSION:3.0
N:Johnson;Mike;;;
FN:Mike Johnson
TEL:27912345678
END:VCARD
BEGIN:VCARD
VERSION:3.0
N:Williams;Sarah;;;
FN:Sarah Williams
TEL;TYPE=CELL:2712345678
END:VCARD
"""
        expected5 = """BEGIN:VCARD
VERSION:3.0
N:Johnson;Mike;;;
FN:Mike Johnson
TEL;TYPE=CELL:+55 27 91234-5678
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
BEGIN:VCARD
VERSION:3.0
N:Williams;Sarah;;;
FN:Sarah Williams
TEL;TYPE=CELL:+55 27 1234-5678
END:VCARD
"""

        # Test case 6: VCARD with no phone numbers
        vcard6 = """BEGIN:VCARD
VERSION:3.0
N:Davis;Tom;;;
FN:Tom Davis
EMAIL:tom@example.com
END:VCARD
"""
        expected6 = """BEGIN:VCARD
VERSION:3.0
N:Davis;Tom;;;
FN:Tom Davis
EMAIL:tom@example.com
END:VCARD
"""

        test_cases = [
            (vcard1, expected1),
            (vcard2, expected2),
            (vcard3, expected3),
            (vcard4, expected4),
            (vcard5, expected5),
            (vcard6, expected6)
        ]

        for i, (input_vcard, expected_output) in enumerate(test_cases):
            with self.subTest(case=i+1):
                # Create temporary files for input and output
                with tempfile.NamedTemporaryFile(mode='w+', delete=False, encoding='utf-8') as input_file:
                    input_file.write(input_vcard)
                    input_path = input_file.name

                output_path = input_path + '.out'

                try:
                    # Process the VCARD
                    process_vcard(input_path, output_path)

                    # Read and verify the output
                    with open(output_path, encoding='utf-8') as output_file:
                        actual_output = output_file.read()

                    self.assertEqual(actual_output, expected_output)

                finally:
                    # Clean up temporary files
                    if os.path.exists(input_path):
                        os.unlink(input_path)
                    if os.path.exists(output_path):
                        os.unlink(output_path)

    def test_script_argument_handling(self):
        """Test the script's command-line argument handling."""

        test_input = """BEGIN:VCARD
VERSION:3.0
N:Test;User;;;
FN:User Test
TEL:+5527912345678
END:VCARD
"""

        # Create a temporary input file
        with tempfile.NamedTemporaryFile(mode='w+', delete=False, encoding='utf-8') as input_file:
            input_file.write(test_input)
            input_path = input_file.name

        output_path = input_path + '.out'

        try:
            test_args = ['python' if os.name == 'nt' else 'python3',
                         'scripts/brazilian_number_processing.py', input_path, output_path]
            # We're just testing that the argument parsing works
            subprocess.call(
                test_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT
            )
            # Check if the output file was created
            self.assertTrue(os.path.exists(output_path))

        finally:
            # Clean up temporary files
            if os.path.exists(input_path):
                os.unlink(input_path)
            if os.path.exists(output_path):
                os.unlink(output_path)


if __name__ == '__main__':
    unittest.main()
