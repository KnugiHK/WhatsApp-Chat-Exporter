from mimetypes import MimeTypes

import pytest

from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device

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
    _process_single_media(data, content, str(media_folder), MimeTypes(), False)
    return message


def test_video_text_becomes_caption(media_folder):
    message = _process(media_folder, _message(VIDEO, "A video caption"), "Media/video.mp4", "video/mp4")
    assert message.caption == "A video caption"
    assert message.media is True


def test_multiline_text_keeps_its_newlines(media_folder):
    message = _process(media_folder, _message(VIDEO, "line one <br>line two"), "Media/video.mp4", "video/mp4")
    assert message.caption == "line one\nline two"


def test_document_text_kept_when_file_is_missing(media_folder):
    message = _process(media_folder, _message(DOCUMENT, "Quarterly report"), "Media/missing.pdf", "application/pdf")
    assert message.caption == "Quarterly report"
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
