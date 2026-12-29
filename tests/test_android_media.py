import sqlite3
from mimetypes import MimeTypes
import pytest
from Whatsapp_Chat_Exporter.android_handler import _process_single_media, _process_single_message
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message, Timing
from Whatsapp_Chat_Exporter.utility import (
    Device,
    JidType,
    OptionalSQL,
    get_media_caption_selection,
)

from unittest.mock import patch
from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection

from mimetypes import MimeTypes
import pytest
from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device


# Android media captions

CHAT = "15550001111@s.whatsapp.net"

# message_type values as stored in message.message_type on the new schema
IMAGE, AUDIO, VIDEO, DOCUMENT, STICKER, DELETED = 1, 2, 3, 9, 20, 15


@pytest.fixture
def media_folder(tmp_path):
    (tmp_path / "Media").mkdir()
    (tmp_path / "Media" / "video.mp4").write_bytes(b"\x00")
    return tmp_path


def _message(message_type, data, caption=None, meta=False):
    message = Message(from_me=False, timestamp=1700000000, time=1700000000,
                      key_id=1, message_type=message_type)
    message.data = data
    message.caption = caption
    message.meta = meta
    return message


def _process(media_folder, message, file_path, mime_type):
    data = ChatCollection()
    chat = data.add_chat(CHAT, ChatStore(Device.ANDROID))
    chat.add_message(1, message)
    content = {"key_remote_jid": CHAT, "message_row_id": 1, "file_path": file_path,
               "mime_type": mime_type, "thumbnail": None, "file_hash": None}
    _process_single_media(data, content, str(media_folder), MimeTypes(), False, set())
    return message


def test_video_text_becomes_caption(media_folder):
    message = _process(media_folder, _message(VIDEO, "A video caption"), "Media/video.mp4", "video/mp4")
    assert message.caption == "A video caption"
    assert message.media is True


def test_multiline_text_keeps_its_newlines(media_folder):
    message = _process(media_folder, _message(VIDEO, "line one <br>line two"), "Media/video.mp4", "video/mp4")
    assert message.caption == "line one\nline two"


def test_text_kept_when_file_is_missing(media_folder):
    message = _process(media_folder, _message(VIDEO, "A video caption"), "Media/missing.mp4", "video/mp4")
    assert message.caption == "A video caption"
    assert message.data == "The media is missing"


def test_image_caption_unchanged(media_folder):
    message = _process(media_folder, _message(IMAGE, "img text", caption="img text"),
                       "Media/missing.jpg", "image/jpeg")
    assert message.caption == "img text"


@pytest.mark.parametrize("message_type, data", [(AUDIO, "voice"), (STICKER, "sticker")])
def test_audio_and_sticker_get_no_caption(media_folder, message_type, data):
    message = _process(media_folder, _message(message_type, data), "Media/missing.bin", None)
    assert message.caption is None


def test_meta_message_gets_no_caption(media_folder):
    message = _process(media_folder, _message(DELETED, "Message deleted", meta=True),
                       "Media/missing.jpg", "image/jpeg")
    assert message.caption is None


def test_media_without_text_gets_no_caption(media_folder):
    message = _process(media_folder, _message(VIDEO, None), "Media/video.mp4", "video/mp4")
    assert message.caption is None


# Documents on the new schema: message.text_data holds the document title (file name),
# and the caption is stored in message_media.media_caption.

def _row(message_type, text_data, media_caption=None):
    return {"_id": 1, "key_remote_jid": CHAT, "chat_subject": None, "sender_jid_row_id": 0,
            "key_from_me": 0, "timestamp": 1700000000000, "key_id": "ABC", "media_wa_type": message_type,
            "received_timestamp": 1700000000000, "read_timestamp": 1700000000000,
            "data": text_data, "jid_type": JidType.PM, "quoted": None, "quoted_data": None,
            "media_caption": media_caption, "transcription_text": None, "status": 0,
            "edit_version": None, "latitude": None, "longitude": None}


def _single(content):
    data = ChatCollection()
    data.set_system("lid_map", {})
    _process_single_message(data, content, True, Timing(0), lid_map={}, mentions_map={}, quoted_mentions_map={})
    return data, data.get_chat(CHAT).get_message(1)


def test_document_caption_comes_from_media_caption(media_folder):
    data, message = _single(_row(DOCUMENT, "Quarterly report.pdf", media_caption="Please sign page 2"))
    assert message.caption == "Please sign page 2"
    content = {"key_remote_jid": CHAT, "message_row_id": 1, "file_path": "Media/missing.pdf",
               "mime_type": "application/pdf", "thumbnail": None, "file_hash": None}
    _process_single_media(data, content, str(media_folder), MimeTypes(), False, set())
    assert message.caption == "Please sign page 2"


def test_document_title_is_not_a_caption(media_folder, caplog):
    data, message = _single(_row(DOCUMENT, "Quarterly report.pdf"))
    assert message.caption is None
    content = {"key_remote_jid": CHAT, "message_row_id": 1, "file_path": "Media/missing.pdf",
               "mime_type": "application/pdf", "thumbnail": None, "file_hash": None}
    _process_single_media(data, content, str(media_folder), MimeTypes(), False, set())
    assert message.caption is None
    assert "fallback" not in caplog.text


def test_video_caption_still_from_text_data():
    _, message = _single(_row(VIDEO, "A video caption"))
    assert message.caption == "A video caption"


def test_deleted_message_shows_no_media_caption():
    _, message = _single(_row(DELETED, None, media_caption="Removed caption"))
    assert message.caption is None


@pytest.mark.parametrize("columns, expected", [
    (
        "message_row_id INTEGER, media_caption TEXT",
        OptionalSQL("message_media.media_caption AS media_caption", ""),
    ),
    ("message_row_id INTEGER", OptionalSQL("NULL AS media_caption", "")),
])
def test_media_caption_selection(columns, expected):
    db = sqlite3.connect(":memory:")
    db.execute(f"CREATE TABLE message_media ({columns})")
    assert get_media_caption_selection(db) == expected

# Android media first-row handling

"""The first row of the media query must be processed like the others."""



class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class FakeDb:
    def cursor(self):
        return None


def test_media_processes_every_row_including_the_first(tmp_path):
    rows = [{"message_row_id": 1}, {"message_row_id": 2}, {"message_row_id": 3}]
    seen = []
    with patch.object(android_handler, "_get_media_count", return_value=len(rows)), \
            patch.object(android_handler, "_get_media_cursor_legacy", return_value=FakeCursor(rows)), \
            patch.object(android_handler, "_process_single_media",
                         side_effect=lambda data, content, *a, **k: seen.append(content["message_row_id"])):
        android_handler.media(FakeDb(), ChatCollection(), str(tmp_path), None, (None, None), None)
    assert seen == [1, 2, 3]

# Android media MIME handling

CHAT_JID = "15550001111@s.whatsapp.net"


def _run(tmp_path, file_exists, file_path="Media/IMG-1.jpg"):
    (tmp_path / "Media").mkdir()
    if file_exists:
        (tmp_path / "Media" / "IMG-1.jpg").write_bytes(b"\xff\xd8\xff")
    data = ChatCollection()
    chat = data.add_chat(CHAT_JID, ChatStore(Device.ANDROID))
    chat.add_message(1, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id="1"))
    content = {"file_path": file_path, "key_remote_jid": CHAT_JID, "message_row_id": 1,
               "mime_type": "image/jpeg", "thumbnail": None, "file_hash": None}
    _process_single_media(data, content, str(tmp_path), MimeTypes(), separate_media=False, created_dirs=set())
    return chat.get_message(1)


def test_missing_file_keeps_marker_and_recorded_type(tmp_path):
    message = _run(tmp_path, file_exists=False)
    assert message.mime == "media"
    assert message.data == "The media is missing"
    assert message.original_mime == "image/jpeg"


@pytest.mark.parametrize("file_path", [None, ""])
def test_media_without_file_path_is_missing(tmp_path, file_path):
    # A media row with no file_path (e.g. never downloaded) is shown as missing, not a crash
    message = _run(tmp_path, file_exists=False, file_path=file_path)
    assert message.mime == "media"
    assert message.data == "The media has not been downloaded"
    assert message.original_mime == "image/jpeg"


def test_existing_file(tmp_path):
    message = _run(tmp_path, file_exists=True)
    assert message.mime == "image/jpeg"
    assert message.original_mime == "image/jpeg"


def test_original_mime_survives_json_round_trip(tmp_path):
    message = _run(tmp_path, file_exists=False)
    assert Message.from_json(message.to_json()).original_mime == "image/jpeg"
