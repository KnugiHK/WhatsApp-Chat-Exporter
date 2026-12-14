from base64 import b64encode
from mimetypes import MimeTypes

import pytest

from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device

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
    _process_single_media(data, content, str(tmp_path), MimeTypes(), separate_media=False)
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


def test_media_paths_are_stored_as_browser_compatible_file_urls(tmp_path):
    media_folder = tmp_path / "WhatsApp Media"
    image = media_folder / "Media" / "IMG 1.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\xff\xd8\xff")
    (media_folder / "thumbnails").mkdir()

    data = ChatCollection()
    chat = data.add_chat(CHAT_JID, ChatStore(Device.ANDROID))
    chat.add_message(1, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id="1"))
    content = {
        "file_path": "Media/IMG 1.jpg",
        "key_remote_jid": CHAT_JID,
        "message_row_id": 1,
        "mime_type": "image/jpeg",
        "thumbnail": b"thumbnail",
        "file_hash": b64encode(b"hash"),
    }

    _process_single_media(data, content, str(media_folder), MimeTypes(), separate_media=False)

    message = chat.get_message(1)
    expected_thumb_uri = (media_folder / "thumbnails" / "68617368.png").as_uri()
    assert message.data == image.as_uri()
    assert message.thumb == expected_thumb_uri


def test_relative_media_paths_remain_relative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    media_folder = "WhatsApp"
    image = tmp_path / media_folder / "Media" / "IMG-1.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\xff\xd8\xff")
    (tmp_path / media_folder / "thumbnails").mkdir()

    data = ChatCollection()
    chat = data.add_chat(CHAT_JID, ChatStore(Device.ANDROID))
    chat.add_message(1, Message(from_me=False, timestamp=1700000000, time=1700000000, key_id="1"))
    content = {
        "file_path": "Media/IMG-1.jpg",
        "key_remote_jid": CHAT_JID,
        "message_row_id": 1,
        "mime_type": "image/jpeg",
        "thumbnail": b"thumbnail",
        "file_hash": b64encode(b"hash"),
    }

    _process_single_media(data, content, media_folder, MimeTypes(), separate_media=False)

    message = chat.get_message(1)
    assert message.data == "WhatsApp/Media/IMG-1.jpg"
    assert message.thumb == "WhatsApp/thumbnails/68617368.png"


def test_original_mime_survives_json_round_trip(tmp_path):
    message = _run(tmp_path, file_exists=False)
    assert Message.from_json(message.to_json()).original_mime == "image/jpeg"
