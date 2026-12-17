from datetime import datetime
from importlib.resources import files
from unittest.mock import patch
from Whatsapp_Chat_Exporter.android_handler import (
    _format_message_for_txt,
    _get_unique_txt_name,
    create_txt,
)
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message, Timing
from Whatsapp_Chat_Exporter.utility import Device

import sqlite3
import pytest
from Whatsapp_Chat_Exporter.android_handler import _get_lid_map, _resolve_mentions
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore
from Whatsapp_Chat_Exporter.utility import Device

import sqlite3
import pytest
from Whatsapp_Chat_Exporter.android_handler import _get_reactions
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device


# Android TXT export

def make_chat(name, text):
    chat = ChatStore(Device.ANDROID, name=name)
    message = Message(
        from_me=True,
        timestamp=1672531200,
        time="00:00",
        key_id="A",
        timezone_offset=Timing(0),
    )
    message.data = text
    chat.add_message("1", message)
    return chat


def read_txt_files(path):
    return {file.name: file.read_text(encoding="utf8") for file in path.iterdir()}


def test_get_unique_txt_name_sanitizes_jid_and_avoids_collisions():
    used_names = set()

    assert _get_unique_txt_name("Chat", "111@s.whatsapp.net", used_names) == "Chat"
    assert (
        _get_unique_txt_name("chat", "222/abc:xyz@s.whatsapp.net", used_names)
        == "chat-222abcxyz@s.whatsapp.net"
    )
    assert (
        _get_unique_txt_name("CHAT", "222/abc:xyz@s.whatsapp.net", used_names)
        == "CHAT-222abcxyz@s.whatsapp.net-2"
    )


def make_message(timestamp, key_id="A"):
    message = Message(
        from_me=True,
        timestamp=timestamp,
        time=timestamp,
        key_id=key_id,
        timezone_offset=Timing(0),
    )
    message.data = "hello"
    return message


class TestFormatMessageForTxt:
    def test_valid_timestamp_includes_the_date(self):
        message = make_message(1672534800)  # 2023-01-01 01:00 UTC
        assert _format_message_for_txt(message, "Contact") == (
            f"[{datetime.fromtimestamp(1672534800).date()} {message.time}] You: hello"
        )

    def test_epoch_timestamp_uses_the_epoch_date(self):
        message = make_message(0)
        assert message.time == "00:00"
        assert _format_message_for_txt(message, "Contact") == (
            f"[{datetime.fromtimestamp(0).date()} 00:00] You: hello"
        )

    def test_ms_scale_timestamp_is_normalized_by_the_message(self):
        message = make_message(1672534800000)
        assert message.timestamp == 1672534800
        assert _format_message_for_txt(message, "Contact") == (
            f"[{datetime.fromtimestamp(1672534800).date()} {message.time}] You: hello"
        )

    def test_negative_timestamp_keeps_the_line(self):
        # #19: a placeholder row whose timestamp is still before the Unix epoch.
        # POSIX renders it as a 1969 date; Windows cannot render it at all and
        # the line is kept with an empty date prefix (see the test below).
        message = make_message(-2064145)
        assert message.time == "00:00"
        assert _format_message_for_txt(message, "Contact").endswith("00:00] You: hello")

    def test_negative_timestamp_on_windows_keeps_the_line_without_a_date(self):
        message = make_message(1672534800)  # 2023-01-01 01:00 UTC
        # On Windows, datetime.fromtimestamp raises OSError 22 for negative values.
        # _format_message_for_txt renders dates through utility._date_from_timestamp,
        # so the platform behavior must be simulated in utility's namespace.
        with patch("Whatsapp_Chat_Exporter.utility.datetime") as mock_datetime:
            mock_datetime.fromtimestamp.side_effect = OSError(22, "Invalid argument")
            assert _format_message_for_txt(message, "Contact") == "[01:00] You: hello"


class TestCreateTxt:
    def test_unique_names_are_unchanged(self, tmp_path):
        """Verify that chats with unique names keep their original file names."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("Alice", "first"))
        data.add_chat("222@s.whatsapp.net", make_chat("Bob", "second"))
        data.add_chat("333@s.whatsapp.net", make_chat(None, "third"))

        create_txt(data, str(tmp_path))

        assert sorted(read_txt_files(tmp_path)) == ["333@s.whatsapp.net.txt", "Alice.txt", "Bob.txt"]

    def test_duplicate_names_do_not_overwrite(self, tmp_path):
        """Verify that chats with the same name are written to separate files."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("Alice", "first"))
        data.add_chat("222@s.whatsapp.net", make_chat("Alice", "second"))
        data.add_chat("123-456@g.us", make_chat("alice", "third"))

        create_txt(data, str(tmp_path))

        files = read_txt_files(tmp_path)
        assert sorted(files) == [
            "Alice-222@s.whatsapp.net.txt",
            "Alice.txt",
            "alice-123-456@g.us.txt",
        ]
        assert "first" in files["Alice.txt"]
        assert "second" in files["Alice-222@s.whatsapp.net.txt"]
        assert "third" in files["alice-123-456@g.us.txt"]

    def test_duplicate_names_keep_line_format(self, tmp_path):
        """Verify that the suffix only affects the file name."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("Alice", "first"))
        data.add_chat("222@s.whatsapp.net", make_chat("Alice", "second"))

        create_txt(data, str(tmp_path))

        files = read_txt_files(tmp_path)
        assert files["Alice-222@s.whatsapp.net.txt"].endswith("00:00] You: second\n")

    def test_suffixed_name_already_in_use(self, tmp_path):
        """Verify that a chat named like a suffixed file name does not cause an overwrite."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("Alice-222@s.whatsapp.net", "first"))
        data.add_chat("333@s.whatsapp.net", make_chat("Alice", "second"))
        data.add_chat("222@s.whatsapp.net", make_chat("Alice", "third"))

        create_txt(data, str(tmp_path))

        files = read_txt_files(tmp_path)
        assert len(files) == 3
        assert "first" in files["Alice-222@s.whatsapp.net.txt"]
        assert "second" in files["Alice.txt"]
        assert "third" in files["Alice-222@s.whatsapp.net-2.txt"]

    def test_names_invalid_on_windows_are_cleaned(self, tmp_path):
        """Verify that characters Windows does not allow in file names are removed (issue: OSError 22)."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("* Team: A/B? *", "first"))
        data.add_chat("222@s.whatsapp.net", make_chat('Say "hi" <now> | later.', "second"))
        data.add_chat("333@s.whatsapp.net", make_chat("Line\nbreak\\slash", "third"))

        create_txt(data, str(tmp_path))

        files = read_txt_files(tmp_path)
        assert sorted(files) == ["Linebreakslash.txt", "Say hi now  later.txt", "Team AB.txt"]
        for name in files:
            assert not set(name) & set('\\/:*?"<>|')

    def test_reserved_and_empty_names(self, tmp_path):
        """Verify that device names get a suffix and a name left empty falls back to the JID."""
        data = ChatCollection()
        data.add_chat("111@s.whatsapp.net", make_chat("CON", "first"))
        data.add_chat("222@s.whatsapp.net", make_chat("nul.backup", "second"))
        data.add_chat("333@s.whatsapp.net", make_chat("***", "third"))
        data.add_chat("444@s.whatsapp.net", make_chat(" . . ", "fourth"))

        create_txt(data, str(tmp_path))

        files = read_txt_files(tmp_path)
        assert sorted(files) == [
            "333@s.whatsapp.net.txt",
            "444@s.whatsapp.net.txt",
            "CON_.txt",
            "nul.backup_.txt",
        ]
        assert "third" in files["333@s.whatsapp.net.txt"]

# Android mention resolution

NAMED_PN_JID = "15550001111@s.whatsapp.net"
UNNAMED_PN_JID = "15550002222@s.whatsapp.net"


@pytest.fixture
def data():
    data = ChatCollection()
    data.set_system("lid_map", {"11111111111111": NAMED_PN_JID, "22222222222222": UNNAMED_PN_JID})
    data.add_chat(NAMED_PN_JID, ChatStore(Device.ANDROID, "Alice"))
    return data


def test_mention_resolved_to_contact_name(data):
    assert _resolve_mentions("Hi @11111111111111, see above", data) == "Hi @Alice, see above"


def test_mention_resolved_to_phone_number_without_contact_name(data):
    assert _resolve_mentions("@22222222222222 thanks", data) == "@15550002222 thanks"


def test_unknown_numbers_are_left_untouched(data):
    text = "Call @33333333333333 or 11111111111111 before 10:00"
    assert _resolve_mentions(text, data) == text


def test_false_positive_email_and_embedded_at_not_resolved(data):
    """Ensure emails or embedded @<digits> do not leak contact names/phone numbers."""
    text = "Email support@11111111111111.com or user@22222222222222org and check @11111111111111abc"
    assert _resolve_mentions(text, data) == text


def test_no_lid_map_or_no_text():
    data = ChatCollection()
    assert _resolve_mentions("Hi @11111111111111", data) == "Hi @11111111111111"
    assert _resolve_mentions(None, data) is None


def test_resolve_mentions_with_null_pn_in_lid_map():
    """Ensure a NULL/None pn_jid in lid_map does not crash and leaves the text untouched."""
    data = ChatCollection()
    data.set_system("lid_map", {"11111111111111": None, None: NAMED_PN_JID})
    assert _resolve_mentions("Hi @11111111111111", data) == "Hi @11111111111111"


def test_get_lid_map():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE jid_map (lid_row_id INTEGER, jid_row_id INTEGER);
        INSERT INTO jid VALUES (1, '11111111111111', 'lid', '11111111111111@lid');
        INSERT INTO jid VALUES (2, '15550001111', 's.whatsapp.net', '15550001111@s.whatsapp.net');
        INSERT INTO jid_map VALUES (1, 2);
    """)
    assert _get_lid_map(db) == {"11111111111111": NAMED_PN_JID}
    db.close()


def test_get_lid_map_ignores_null_lid_or_pn():
    """Ensure rows where lid.user or pn.raw_string are NULL are excluded from the map."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
        CREATE TABLE jid_map (lid_row_id INTEGER, jid_row_id INTEGER);
        -- Valid pair
        INSERT INTO jid VALUES (1, '11111111111111', 'lid', '11111111111111@lid');
        INSERT INTO jid VALUES (2, '15550001111', 's.whatsapp.net', '15550001111@s.whatsapp.net');
        -- NULL lid.user
        INSERT INTO jid VALUES (3, NULL, 'lid', '33333333333333@lid');
        INSERT INTO jid VALUES (4, '15550003333', 's.whatsapp.net', '15550003333@s.whatsapp.net');
        -- NULL pn.raw_string
        INSERT INTO jid VALUES (5, '44444444444444', 'lid', '44444444444444@lid');
        INSERT INTO jid VALUES (6, '15550004444', 's.whatsapp.net', NULL);
        -- Both NULL
        INSERT INTO jid VALUES (7, NULL, 'lid', NULL);
        INSERT INTO jid VALUES (8, NULL, 's.whatsapp.net', NULL);

        INSERT INTO jid_map VALUES (1, 2), (3, 4), (5, 6), (7, 8);
    """)
    assert _get_lid_map(db) == {"11111111111111": NAMED_PN_JID}
    db.close()

# Android reactions

# Minimal subset of the new msgstore.db schema used by _get_reactions.
SCHEMA = """
CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, raw_string TEXT);
CREATE TABLE jid_map (lid_row_id INTEGER, jid_row_id INTEGER);
CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER);
CREATE TABLE message_add_on (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, parent_message_row_id INTEGER,
                             from_me INTEGER, sender_jid_row_id INTEGER);
CREATE TABLE message_add_on_reaction (message_add_on_row_id INTEGER, reaction TEXT, sender_timestamp INTEGER);
"""

GROUP_JID = "120363000000000000@g.us"
PRIVATE_PN_JID = "15550002222@s.whatsapp.net"


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO jid VALUES (?, ?, ?, ?)", [
        (1, "120363000000000000", "g.us", GROUP_JID),
        (2, "11111111111111", "lid", "11111111111111@lid"),  # group member, known by LID
        (3, "15550001111", "s.whatsapp.net", "15550001111@s.whatsapp.net"),  # that member's phone number
        (4, "22222222222222", "lid", "22222222222222@lid"),  # 1:1 chat stored under a LID
        (5, "15550002222", "s.whatsapp.net", PRIVATE_PN_JID),  # that chat's phone number
    ])
    db.executemany("INSERT INTO jid_map VALUES (?, ?)", [(2, 3), (4, 5)])
    db.executemany("INSERT INTO chat VALUES (?, ?)", [(10, 1), (11, 4)])
    db.executemany("INSERT INTO message_add_on VALUES (?, ?, ?, ?, ?)", [
        (100, 10, 1000, 0, 2),  # LID member reacts in the group
        (101, 11, 1001, 0, 4),  # contact reacts in the LID-keyed 1:1 chat
    ])
    db.executemany("INSERT INTO message_add_on_reaction VALUES (?, ?, ?)", [(100, "👍", 0), (101, "❤️", 0)])
    yield db
    db.close()


def _collection(jid_map_exists, private_chat_jid=PRIVATE_PN_JID):
    """Chats keyed the way the message query keys them (phone number JID when jid_map resolves a LID)."""
    data = ChatCollection()
    data.set_system("jid_map_exists", jid_map_exists)
    for chat_jid, message_id in ((GROUP_JID, 1000), (private_chat_jid, 1001)):
        chat = data.add_chat(chat_jid, ChatStore(Device.ANDROID))
        chat.add_message(message_id, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id=message_id))
    return data


def test_reaction_sender_lid_resolved_to_phone_number(db):
    data = _collection(jid_map_exists=True)
    _get_reactions(db, data)
    assert data[GROUP_JID].get_message(1000).reactions == {"15550001111": "👍"}


def test_reaction_in_lid_keyed_chat_is_not_dropped(db):
    data = _collection(jid_map_exists=True)
    _get_reactions(db, data)
    assert data[PRIVATE_PN_JID].get_message(1001).reactions == {"15550002222": "❤️"}


def test_reactions_without_jid_map_table(db):
    db.execute("DROP TABLE jid_map")
    data = _collection(jid_map_exists=False, private_chat_jid="22222222222222@lid")
    _get_reactions(db, data)
    assert data[GROUP_JID].get_message(1000).reactions == {"11111111111111": "👍"}
    assert data["22222222222222@lid"].get_message(1001).reactions == {"22222222222222": "❤️"}


def test_reaction_unmapped_lid_falls_back_to_lid(db):
    # Insert an LID that has NO entry in jid_map
    db.execute("INSERT INTO jid VALUES (6, '33333333333333', 'lid', '33333333333333@lid')")
    db.execute("INSERT INTO message_add_on VALUES (102, 10, 1002, 0, 6)")
    db.execute("INSERT INTO message_add_on_reaction VALUES (102, '🔥', 0)")
    
    data = _collection(jid_map_exists=True)
    # Add the message we are testing against
    data[GROUP_JID].add_message(1002, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id=1002))
    
    _get_reactions(db, data)
    
    # It should fall back to the raw LID string because sender_pn will be NULL
    assert data[GROUP_JID].get_message(1002).reactions == {"33333333333333": "🔥"}

def test_reaction_standard_phone_number_is_unaffected(db):
    # JID row 5 is already a standard phone number (from your fixture)
    db.execute("INSERT INTO message_add_on VALUES (103, 10, 1003, 0, 5)")
    db.execute("INSERT INTO message_add_on_reaction VALUES (103, '😂', 0)")
    
    data = _collection(jid_map_exists=True)
    data[GROUP_JID].add_message(1003, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id=1003))
    
    _get_reactions(db, data)
    
    # It should correctly bypass the map and return the phone number
    assert data[GROUP_JID].get_message(1003).reactions == {"15550002222": "😂"}
