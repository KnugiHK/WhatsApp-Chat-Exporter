import re
import pytest
from mimetypes import MimeTypes
from pathlib import Path
from unittest.mock import patch

from Whatsapp_Chat_Exporter import android_handler, ios_handler
from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device, _to_html_media_path


class _MediaCursor:
    def __init__(self, rows):
        self.rows = iter(rows)

    def fetchone(self):
        return next(self.rows, None)


class _MediaDatabase:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


def _run_android_media(media_folder, store, rows):
    cursor = _MediaCursor(rows)
    with (
        patch.object(android_handler, "_get_media_count", return_value=len(rows)),
        patch.object(android_handler, "_get_media_cursor_legacy", return_value=cursor),
    ):
        android_handler.media(
            _MediaDatabase(cursor), store, media_folder, None, (None, None), False,
            separate_media=True,
        )


def test_to_html_media_path_converts_absolute_windows_and_relative_paths():
    assert _to_html_media_path(
        r"C:\\Backups\WhatsApp\separated\Alice\img.jpg", r"C:\\Backups\WhatsApp"
    ) == "separated/Alice/img.jpg"
    assert _to_html_media_path(
        r"C:\users\user\WhatsAppMedia\images\abc.jpg", r"C:\users\user\WhatsAppMedia"
    ) == "images/abc.jpg"
    assert _to_html_media_path(
        r"WhatsApp\separated\Alice\img.jpg", "WhatsApp"
    ) == "separated/Alice/img.jpg"


def test_process_single_media_uses_relative_posix_paths_with_abs_media_folder(tmp_path: Path):
    media_dir = tmp_path / "WhatsApp"
    (media_dir / "Media").mkdir(parents=True)
    (media_dir / "Media" / "IMG.jpg").write_bytes(b"jpg")

    store = ChatCollection()
    chat = ChatStore(Device.ANDROID, "Alice")
    msg = Message(from_me=True, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
    chat.add_message(1, msg)
    store.add_chat("123@s.whatsapp.net", chat)

    _run_android_media(
        str(media_dir.resolve()),
        store,
        [{
            "key_remote_jid": "123@s.whatsapp.net",
            "message_row_id": 1,
            "file_path": "Media/IMG.jpg",
            "mime_type": "image/jpeg",
            "thumbnail": None,
            "file_hash": None,
        }],
    )

    expected_base = f"file:///{media_dir.resolve().as_posix().lstrip('/')}/"
    assert chat.media_base == expected_base
    assert msg.data == "separated/Alice/IMG.jpg"
    assert "\\" not in msg.data
    assert not Path(msg.data).is_absolute()


def test_android_media_pipeline_preserves_relative_media_folder(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    media_folder = "WhatsApp"
    media_file = Path(media_folder) / "Media" / "IMG.jpg"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"jpg")

    chat_id = "123@s.whatsapp.net"
    chat = ChatStore(Device.ANDROID, "Alice")
    message = Message(
        from_me=True, timestamp=1700000000, time="12:00", key_id="k1", message_type=1
    )
    chat.add_message(1, message)
    store = ChatCollection()
    store.add_chat(chat_id, chat)

    _run_android_media(
        media_folder,
        store,
        [{
            "key_remote_jid": chat_id,
            "message_row_id": 1,
            "file_path": "Media/IMG.jpg",
            "mime_type": "image/jpeg",
            "thumbnail": None,
            "file_hash": None,
        }],
    )

    assert chat.media_base == "WhatsApp/"
    assert message.data == "separated/Alice/IMG.jpg"
    assert not Path(message.data).is_absolute()


def test_android_media_base_formats_windows_posix_and_relative_paths():
    cases = [
        (
            r"C:\WhatsAppMedia\\",
            "\\",
            True,
            "file:///C:/WhatsAppMedia/",
        ),
        (
            "/Users/alice/WhatsAppMedia/",
            "/",
            True,
            "file:///Users/alice/WhatsAppMedia/",
        ),
        (
            "WhatsAppMedia/",
            "/",
            False,
            "WhatsAppMedia/",
        ),
    ]

    for media_folder, sep, is_abs, expected in cases:
        chat = ChatStore(Device.ANDROID, "Alice")
        store = ChatCollection()
        store.add_chat("123@s.whatsapp.net", chat)

        with (
            patch("os.sep", sep),
            patch("os.path.isabs", return_value=is_abs),
            patch.object(android_handler.Path, "mkdir"),
            patch.object(android_handler, "_process_single_media"),
        ):
            _run_android_media(
                media_folder,
                store,
                [{}],
            )

        assert chat.media_base == expected


def test_android_media_base_is_not_overwritten_when_already_set(tmp_path: Path):
    chat = ChatStore(Device.ANDROID, "Alice")
    chat.media_base = "custom_base/"
    message = Message(
        from_me=True, timestamp=1700000000, time="12:00", key_id="k1", message_type=1
    )
    chat.add_message(1, message)
    store = ChatCollection()
    store.add_chat("123@s.whatsapp.net", chat)

    _process_single_media(
        store,
        {
            "key_remote_jid": "123@s.whatsapp.net",
            "message_row_id": 1,
            "file_path": "photo.jpg",
            "mime_type": "image/jpeg",
            "thumbnail": None,
            "file_hash": None,
        },
        str(tmp_path),
        MimeTypes(),
        False,
    )

    assert chat.media_base == "custom_base/"


def _run_ios_process(
    media_folder: str | Path,
    *,
    separate_media: bool = False,
    fix_dot_files: bool = False,
    filename: str = "photo.jpg",
    create_file: bool = True,
    initial_media_base: str = "",
) -> tuple[ChatStore, Message]:
    media_path = Path(media_folder)
    if create_file:
        media_file = media_path / "Message" / filename
        media_file.parent.mkdir(parents=True, exist_ok=True)
        media_file.write_bytes(b"image")

    chat_id = "123@s.whatsapp.net"
    chat = ChatStore(Device.IOS, "Alice")
    chat.media_base = initial_media_base
    message = Message(from_me=True, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
    chat.add_message("message-1", message)
    data = ChatCollection()
    data.add_chat(chat_id, chat)

    ios_handler.process_media_item(
        {
            "ZMEDIALOCALPATH": filename,
            "ZCONTACTJID": chat_id,
            "ZMESSAGE": "message-1",
            "ZVCARDSTRING": None,
            "ZTITLE": None,
        },
        data,
        str(media_folder),
        MimeTypes(),
        separate_media=separate_media,
        fix_dot_files=fix_dot_files,
    )
    return chat, message


def test_process_media_item_uses_relative_posix_paths_with_abs_media_folder(tmp_path: Path):
    media_folder = (tmp_path / "AppDomainGroup-group.net.whatsapp.WhatsApp.shared").resolve()
    chat, message = _run_ios_process(media_folder, separate_media=True)

    expected_base = f"file:///{media_folder.as_posix().lstrip('/')}/"
    assert chat.media_base == expected_base
    assert message.data == "separated/Alice/photo.jpg"
    assert "\\" not in chat.media_base
    assert "\\" not in message.data
    assert not Path(message.data).is_absolute()


def test_process_media_item_in_place_with_abs_media_folder(tmp_path: Path):
    media_folder = (tmp_path / "WhatsAppMedia").resolve()
    chat, message = _run_ios_process(media_folder, separate_media=False)

    expected_base = f"file:///{media_folder.as_posix().lstrip('/')}/"
    assert chat.media_base == expected_base
    assert message.data == "Message/photo.jpg"
    assert "\\" not in chat.media_base
    assert "\\" not in message.data
    assert not Path(message.data).is_absolute()


def test_process_media_item_preserves_relative_media_folder(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    media_folder = Path("AppDomainGroup-group.net.whatsapp.WhatsApp.shared")
    chat, message = _run_ios_process(media_folder, separate_media=False)

    assert chat.media_base == "AppDomainGroup-group.net.whatsapp.WhatsApp.shared/"
    assert message.data == "Message/photo.jpg"
    assert "\\" not in chat.media_base
    assert "\\" not in message.data


def test_process_media_item_fix_dot_files_updates_stored_path(tmp_path: Path):
    media_folder = (tmp_path / "WhatsAppMedia").resolve()
    _, message = _run_ios_process(
        media_folder, fix_dot_files=True, filename="photo."
    )

    assert message.data == "Message/photo"
    assert "\\" not in message.data
    assert not Path(message.data).is_absolute()


def test_process_media_item_missing_media(tmp_path: Path):
    media_folder = tmp_path / "WhatsAppMedia"
    _, message = _run_ios_process(media_folder, create_file=False)

    assert message.data == "The media is missing"
    assert message.mime == "media"
    assert message.meta is True


def test_media_base_formats_windows_posix_and_relative_paths():
    cases = [
        # (media_folder, os_sep, is_abs, expected_media_base)
        (
            r"C:\AppDomainGroup-group.net.whatsapp.WhatsApp.shared\\",
            "\\",
            True,
            "file:///C:/AppDomainGroup-group.net.whatsapp.WhatsApp.shared/",
        ),
        (
            r"C:\AppDomainGroup-group.net.whatsapp.WhatsApp.shared",
            "\\",
            True,
            "file:///C:/AppDomainGroup-group.net.whatsapp.WhatsApp.shared/",
        ),
        (
            "/Users/alice/WhatsAppMedia/",
            "/",
            True,
            "file:///Users/alice/WhatsAppMedia/",
        ),
        (
            "/Users/alice/WhatsAppMedia",
            "/",
            True,
            "file:///Users/alice/WhatsAppMedia/",
        ),
        (
            "AppDomainGroup-group.net.whatsapp.WhatsApp.shared",
            "/",
            False,
            "AppDomainGroup-group.net.whatsapp.WhatsApp.shared/",
        ),
        (
            "WhatsApp/",
            "/",
            False,
            "WhatsApp/",
        ),
    ]

    for media_folder, sep, is_abs, expected in cases:
        chat = ChatStore(Device.IOS, "Alice")
        msg = Message(from_me=True, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
        chat.add_message("message-1", msg)
        data = ChatCollection()
        data.add_chat("123@s.whatsapp.net", chat)

        with (
            patch("os.sep", sep),
            patch("os.path.isabs", return_value=is_abs),
            patch("os.path.isfile", return_value=False),
        ):
            ios_handler.process_media_item(
                {
                    "ZMEDIALOCALPATH": "photo.jpg",
                    "ZCONTACTJID": "123@s.whatsapp.net",
                    "ZMESSAGE": "message-1",
                    "ZVCARDSTRING": None,
                    "ZTITLE": None,
                },
                data,
                media_folder,
                MimeTypes(),
                separate_media=False,
            )

        assert chat.media_base == expected
        assert not chat.media_base.startswith("file:////")
        assert "\\" not in chat.media_base


def test_media_base_not_overwritten_when_already_set(tmp_path: Path):
    media_folder = tmp_path / "WhatsAppMedia"
    chat, _ = _run_ios_process(
        media_folder,
        create_file=False,
        initial_media_base="custom_base/",
    )

    assert chat.media_base == "custom_base/"


# vCards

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
