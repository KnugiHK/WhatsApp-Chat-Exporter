import sqlite3

from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection

JID = "1555000@s.whatsapp.net"


def export_contacts(rows):
    """Run contacts() on (jid, display_name, wa_name, status) rows of wa_contacts."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE wa_contacts (jid TEXT, display_name TEXT, wa_name TEXT, status TEXT)")
    db.executemany("INSERT INTO wa_contacts VALUES (?, ?, ?, ?)", rows)
    data = ChatCollection()
    assert android_handler.contacts(db, data, None)
    return data


class TestDuplicateContacts:
    """wa_contacts can hold several rows for one WhatsApp ID (#250)."""

    def test_later_row_fills_in_what_is_missing(self):
        data = export_contacts([
            (JID, None, None, None),
            (JID, "Alice", None, "hello there"),
        ])
        assert len(data) == 1
        chat = data.get_chat(JID)
        assert chat.name == "Alice"
        assert chat.status == "hello there"

    def test_first_non_empty_values_are_kept(self):
        data = export_contacts([
            (JID, "Alice", None, "first status"),
            (JID, "Alice Work", None, "second status"),
            (JID, None, None, None),
        ])
        chat = data.get_chat(JID)
        assert chat.name == "Alice"
        assert chat.status == "first status"

    def test_distinct_ids_are_still_separate_chats(self):
        data = export_contacts([
            (JID, "Alice", None, None),
            ("1555001@s.whatsapp.net", None, "Bob", None),
        ])
        assert len(data) == 2
        assert data.get_chat("1555001@s.whatsapp.net").name == "Bob"
