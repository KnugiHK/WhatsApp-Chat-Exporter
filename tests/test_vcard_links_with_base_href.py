"""vCard links are resolved against <base href="{{ media_base }}">, the media folder."""
import re
from pathlib import Path

import pytest

from Whatsapp_Chat_Exporter import android_handler, ios_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message

JID = "123@s.whatsapp.net"


def _store(platform):
    store = ChatCollection()
    chat = ChatStore(platform, "Test Chat")
    message = Message(from_me=True, timestamp=1700000000, time="12:00", key_id="k1")
    chat.add_message(1, message)
    store.add_chat(JID, chat)
    return store, message


def _href(message):
    return re.findall(r'href="([^"]+)"', str(message.data))


@pytest.mark.parametrize("absolute", [False, True])
def test_android_vcard_link_is_relative_to_the_media_folder(tmp_path, monkeypatch, absolute):
    monkeypatch.chdir(tmp_path)
    media_folder = str(tmp_path / "WhatsApp") if absolute else "WhatsApp"
    path = Path(media_folder) / "vCards"
    path.mkdir(parents=True)
    store, message = _store("android")
    android_handler._process_vcard_row(
        {"message_row_id": 1, "key_remote_jid": JID, "vcard": "BEGIN:VCARD", "media_name": "Alice"},
        str(path), store, media_folder)
    assert _href(message) == ["vCards/Alice.vcf"]
    assert (path / "Alice.vcf").is_file()


@pytest.mark.parametrize("absolute", [False, True])
def test_ios_vcard_link_is_relative_to_the_media_folder(tmp_path, monkeypatch, absolute):
    monkeypatch.chdir(tmp_path)
    media_folder = str(tmp_path / "Shared") if absolute else "Shared"
    path = Path(media_folder) / "Message" / "vCards"
    path.mkdir(parents=True)
    store, message = _store("ios")
    ios_handler.process_vcard_item(
        {"ZMESSAGE": 1, "ZCONTACTJID": JID, "ZVCARDSTRING": "BEGIN:VCARD", "ZVCARDNAME": "Alice"},
        str(path), store, media_folder)
    assert _href(message) == ["Message/vCards/Alice.vcf"]
