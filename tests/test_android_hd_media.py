"""Media sent in HD is stored twice by WhatsApp, and must be exported once."""
import sqlite3

import pytest

from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device

CHAT = "15550001111@s.whatsapp.net"
SD, HD, REPLY = 1, 2, 3

SCHEMA = """
    CREATE TABLE jid (_id INTEGER PRIMARY KEY, raw_string TEXT, type INTEGER);
    CREATE TABLE jid_map (lid_row_id INTEGER, jid_row_id INTEGER);
    CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER);
    CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, sender_jid_row_id INTEGER,
        timestamp INTEGER);
    CREATE TABLE message_media (message_row_id INTEGER, file_path TEXT, message_url TEXT, mime_type TEXT,
        media_key BLOB, file_hash TEXT);
    CREATE TABLE media_hash_thumbnail (media_hash TEXT, thumbnail BLOB);
    INSERT INTO jid VALUES (1, '15550001111@s.whatsapp.net', 0);
    INSERT INTO chat VALUES (1, 1);
"""
ASSOCIATION_SCHEMA = """
    CREATE TABLE message_association (_id INTEGER PRIMARY KEY, child_message_row_id INTEGER,
        parent_message_row_id INTEGER, association_type INTEGER)
"""


def _export(folder, existing=("sd.jpg", "hd.jpg"), association_type=12, **hd_attributes):
    """Export a standard copy, an HD copy and a reply to the HD copy; return the chat."""
    (folder / "Media").mkdir()
    for name in existing:
        (folder / "Media" / name).write_bytes(name.encode())

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    if association_type is not None:
        db.execute(ASSOCIATION_SCHEMA)
        db.execute("INSERT INTO message_association VALUES (1, ?, ?, ?)", (HD, SD, association_type))

    data = ChatCollection()
    chat = data.add_chat(CHAT, ChatStore(Device.ANDROID, "Friend"))
    for row_id in (SD, HD, REPLY):
        db.execute("INSERT INTO message VALUES (?, 1, 0, 1700000000000)", (row_id,))
        chat.add_message(row_id, Message(from_me=False, timestamp=1700000000, time=1700000000,
                                         key_id=f"KEY{row_id}", message_type=1))
    for row_id, name in ((SD, "sd.jpg"), (HD, "hd.jpg")):
        db.execute("INSERT INTO message_media VALUES (?, ?, NULL, 'image/jpeg', NULL, NULL)",
                   (row_id, f"Media/{name}"))
    for key, value in hd_attributes.items():
        setattr(chat.get_message(HD), key, value)
    chat.get_message(REPLY).data = "Nice"
    chat.get_message(REPLY).reply = f"KEY{HD}"

    android_handler.media(db, data, str(folder), None, (None, None), False, separate_media=False)
    android_handler.merge_hd_media(db, data)
    return data, chat


@pytest.mark.parametrize("association_type", [7, 12])
def test_hd_pair_becomes_one_message(tmp_path, association_type):
    _, chat = _export(tmp_path, association_type=association_type)
    assert list(chat.keys()) == [SD, REPLY]
    message = chat.get_message(SD)
    assert (message.data, message.sd_data, message.hd) == ("Media/hd.jpg", "Media/sd.jpg", True)
    assert message.file_name == "hd.jpg"


def test_details_of_the_hd_copy_are_kept(tmp_path):
    _, chat = _export(tmp_path, caption="Beach", reactions={"You": "\U0001f44d"})
    message = chat.get_message(SD)
    assert message.caption == "Beach"
    assert message.reactions == {"You": "\U0001f44d"}
    assert chat.get_message(REPLY).reply == message.key_id


def test_standard_copy_is_used_when_the_hd_file_is_missing(tmp_path):
    _, chat = _export(tmp_path, existing=["sd.jpg"])
    assert list(chat.keys()) == [SD, REPLY]
    message = chat.get_message(SD)
    assert (message.data, message.sd_data, message.hd) == ("Media/sd.jpg", None, False)


def test_hd_copy_is_used_when_the_standard_file_is_missing(tmp_path):
    _, chat = _export(tmp_path, existing=["hd.jpg"])
    message = chat.get_message(SD)
    assert (message.data, message.sd_data, message.hd) == ("Media/hd.jpg", None, True)
    assert message.meta is False


@pytest.mark.parametrize("association_type", [None, 2])
def test_other_media_is_not_merged(tmp_path, association_type):
    # No association table (older WhatsApp), and an association that is not an HD copy
    _, chat = _export(tmp_path, association_type=association_type)
    assert list(chat.keys()) == [SD, HD, REPLY]
    assert chat.get_message(SD).hd is False


def test_later_export_keeps_hd_media_deleted_from_the_device(tmp_path):
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
    _, earlier = _export(tmp_path / "first")
    _, later = _export(tmp_path / "second", existing=[])
    earlier.merge_with(later)
    message = earlier.get_message(SD)
    assert (message.data, message.sd_data, message.hd) == ("Media/hd.jpg", "Media/sd.jpg", True)


@pytest.mark.parametrize("template_name", ["whatsapp.html", "whatsapp_old.html"])
@pytest.mark.parametrize("existing, badge", [
    (["sd.jpg", "hd.jpg"], '<a href="Media/sd.jpg" title="Open the non-HD version"'),
    (["hd.jpg"], "<span"),
    (["sd.jpg"], None),
])
def test_badge(tmp_path, template_name, existing, badge):
    data, chat = _export(tmp_path, existing=existing)
    template = android_handler.setup_template(template_name, False, experimental=True)
    html = template.render(name="Friend", msgs=list(chat.values()), my_avatar=None, their_avatar=None,
                           their_avatar_thumb=None, w3css="", tailwindcss="", embed_css=False, next=False,
                           previous=False, status=None, media_base="", headline="", msg_map={}.get)
    assert (">HD</" in html) is (badge is not None)
    if badge:
        assert badge in html
