import re
import sqlite3
import pytest
from mimetypes import MimeTypes
from pathlib import Path
from unittest.mock import patch
from Whatsapp_Chat_Exporter import android_handler, ios_handler
from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message, Timing
from Whatsapp_Chat_Exporter.utility import Device, _to_html_media_path

import logging
from pathlib import Path
from types import SimpleNamespace
from Whatsapp_Chat_Exporter.__main__ import handle_media_directory, validate_args, setup_argument_parser

import sys
import time
import pytest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from Whatsapp_Chat_Exporter import __main__ as exporter_main
from Whatsapp_Chat_Exporter import media_timestamp


# HTML media paths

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
        set(),
    )

    assert chat.media_base == "custom_base/"


def _ios_media_db(media_items: list[tuple]) -> sqlite3.Connection:
    """An iOS message database holding one media item per tuple.

    Each item is (message key, local path) or optionally
    (message key, local path, title, metadata).
    """
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK, ZCONTACTJID);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK, ZMEMBERJID);
        CREATE TABLE ZWAMESSAGE (Z_PK, ZCHATSESSION, ZGROUPMEMBER, ZMESSAGEDATE);
        CREATE TABLE ZWAMEDIAITEM (
            ZMESSAGE, ZMEDIALOCALPATH, ZMEDIAURL, ZVCARDSTRING, ZMEDIAKEY, ZTITLE, ZMETADATA
        );
        INSERT INTO ZWACHATSESSION VALUES (1, '123@s.whatsapp.net');
    """)
    for item in media_items:
        key, local_path = item[0], item[1]
        title = item[2] if len(item) > 2 else None
        metadata = item[3] if len(item) > 3 else None
        db.execute("INSERT INTO ZWAMESSAGE VALUES (?, 1, NULL, 0)", (key,))
        db.execute(
            "INSERT INTO ZWAMEDIAITEM VALUES (?, ?, NULL, NULL, NULL, ?, ?)",
            (key, local_path, title, metadata),
        )
    return db


def _run_ios_media(data: ChatCollection, media_folder: str | Path, media_items, **options):
    ios_handler.media(
        _ios_media_db(media_items), data, str(media_folder), None, (None, None), False, **options
    )


def test_android_missing_media_excludes_undownloaded_media(tmp_path: Path, caplog):
    store = ChatCollection()
    chat = ChatStore(Device.ANDROID, "Alice")
    for row_id in (1, 2, 3):
        chat.add_message(row_id, Message(from_me=True, timestamp=1700000000, time="12:00",
                                         key_id=f"k{row_id}", message_type=1))
    store.add_chat("123@s.whatsapp.net", chat)
    (tmp_path / "Media").mkdir()
    (tmp_path / "Media" / "found.jpg").write_bytes(b"jpg")
    row = {"key_remote_jid": "123@s.whatsapp.net", "mime_type": "image/jpeg",
           "thumbnail": None, "file_hash": None}

    _run_android_media(str(tmp_path), store, [
        {**row, "message_row_id": 1, "file_path": "Media/found.jpg"},
        {**row, "message_row_id": 2, "file_path": "Media/missing.jpg"},
        {**row, "message_row_id": 3, "file_path": None},
    ])

    assert "1 of 2 media files were not found" in caplog.text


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

    _run_ios_media(
        data, media_folder, [("message-1", filename)],
        separate_media=separate_media, fix_dot_files=fix_dot_files,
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


def test_ios_process_media_item_resolves_caption_mentions(tmp_path: Path):
    media_folder = tmp_path / "WhatsAppMedia"
    media_file = media_folder / "Message" / "85212345678.jpg"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"image")

    data = ChatCollection()
    chat = ChatStore(Device.IOS, "Group")
    msg = Message(from_me=False, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
    chat.add_message("message-1", msg)
    data.add_chat("group@g.us", chat)
    data.add_chat("12345678213456456@lid", ChatStore(Device.IOS, "Bob"))
    data.add_chat("85212345678@s.whatsapp.net", ChatStore(Device.IOS, "Alice"))

    ios_handler.process_media_item(
        {
            "ZCONTACTJID": "group@g.us",
            "ZMESSAGE": "message-1",
            "ZMEDIALOCALPATH": "85212345678.jpg",
            "ZVCARDSTRING": "image/jpeg",
            "ZTITLE": "Photo with @12345678213456456 and @85212345678",
            "ZMETADATA": None,
        },
        data,
        str(media_folder),
        MimeTypes(),
        False,
        set(),
    )

    assert msg.caption == "Photo with @Bob and @Alice"
    assert msg.data == "Message/85212345678.jpg"


def test_ios_process_media_item_caption_prefers_zmetadata_over_regex_fallback(tmp_path: Path):
    media_folder = tmp_path / "WhatsAppMedia"
    media_file = media_folder / "Message" / "photo.jpg"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"image")

    data = ChatCollection()
    chat = ChatStore(Device.IOS, "Group")
    msg_meta = Message(from_me=False, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
    msg_fallback = Message(from_me=False, timestamp=1700000001, time="12:00", key_id="k2", message_type=1)
    chat.add_message("message-1", msg_meta)
    chat.add_message("message-2", msg_fallback)
    data.add_chat("group@g.us", chat)
    data.add_chat("5551234@lid", ChatStore(Device.IOS, "LID Name"))
    data.add_chat("5551234@s.whatsapp.net", ChatStore(Device.IOS, "Phone Name"))

    # field 8 -> "5551234@s.whatsapp.net"
    jid = b"5551234@s.whatsapp.net"
    metadata = bytes([0x42, len(jid)]) + jid

    ios_handler.process_media_item(
        {
            "ZCONTACTJID": "group@g.us",
            "ZMESSAGE": "message-1",
            "ZMEDIALOCALPATH": "photo.jpg",
            "ZVCARDSTRING": "image/jpeg",
            "ZTITLE": "With @5551234",
            "ZMETADATA": metadata,
        },
        data,
        str(media_folder),
        MimeTypes(),
        False,
        set(),
    )
    ios_handler.process_media_item(
        {
            "ZCONTACTJID": "group@g.us",
            "ZMESSAGE": "message-2",
            "ZMEDIALOCALPATH": "photo.jpg",
            "ZVCARDSTRING": "image/jpeg",
            "ZTITLE": "Fallback @5551234",
            "ZMETADATA": None,
        },
        data,
        str(media_folder),
        MimeTypes(),
        False,
        set(),
    )

    assert msg_meta.caption == "With @Phone Name"
    assert msg_fallback.caption == "Fallback @LID Name"


def test_ios_media_resolves_caption_mentions_from_mediaitem_zmetadata(tmp_path: Path):
    media_folder = tmp_path / "WhatsAppMedia"
    media_file = media_folder / "Message" / "photo.jpg"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"image")

    data = ChatCollection()
    chat = ChatStore(Device.IOS, "Group")
    msg = Message(from_me=False, timestamp=1700000000, time="12:00", key_id="k1", message_type=1)
    chat.add_message("message-1", msg)
    data.add_chat("123@s.whatsapp.net", chat)
    data.add_chat("5551234@lid", ChatStore(Device.IOS, "LID Name"))
    data.add_chat("5551234@s.whatsapp.net", ChatStore(Device.IOS, "Phone Name"))

    jid = b"5551234@s.whatsapp.net"
    metadata = bytes([0x42, len(jid)]) + jid

    _run_ios_media(
        data,
        media_folder,
        [("message-1", "photo.jpg", "With @5551234", metadata)],
    )

    assert msg.caption == "With @Phone Name"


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
            _run_ios_media(data, media_folder, [("message-1", "photo.jpg")])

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


def test_ios_media_count_skips_items_without_a_local_file(tmp_path: Path, caplog):
    chat = ChatStore(Device.IOS, "Alice")
    for key in ("downloaded", "not-downloaded"):
        chat.add_message(key, Message(from_me=True, timestamp=1700000000, time="12:00", key_id=key))
    data = ChatCollection()
    data.add_chat("123@s.whatsapp.net", chat)

    with caplog.at_level(logging.INFO):
        _run_ios_media(data, tmp_path, [("downloaded", "photo.jpg"), ("not-downloaded", None)])

    assert "Processed 1 media" in caplog.text


@pytest.mark.parametrize("absolute", [False, True])
def test_ios_avatars_are_relative_to_media_base(tmp_path: Path, monkeypatch, absolute):
    monkeypatch.chdir(tmp_path)
    media_folder = str(tmp_path / "Shared") if absolute else "Shared"
    profile = Path(media_folder) / "Media" / "Profile"
    profile.mkdir(parents=True)
    (profile / "123-1.jpg").write_bytes(b"jpg")
    (profile / "123-1.thumb").write_bytes(b"thumb")

    chat = ChatStore(Device.IOS, "Alice", media_folder)
    data = ChatCollection()
    data.add_chat("123@s.whatsapp.net", chat)
    ios_handler.process_contact_avatars(chat, media_folder, "123@s.whatsapp.net")
    _run_ios_media(data, media_folder, [])

    # A chat without media still needs media_base, or its avatars resolve against the output folder
    assert chat.media_base.endswith("Shared/")
    assert chat.my_avatar == "Media/Profile/Photo.jpg"
    assert chat.their_avatar == "Media/Profile/123-1.jpg"
    assert chat.their_avatar_thumb == "Media/Profile/123-1.thumb"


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

# Media directories

def test_handle_media_directory_trailing_slash_on_media_path(tmp_path):
    """os.path.basename('D:\\...\\WhatsApp\\') returns '' unless normalized first."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    # Trailing slash often breaks naive os.path.basename() fixes
    args = _make_args(
        media=str(source) + "/",
        output=str(output),
        move_media=False,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"


def test_handle_media_directory_relative_media_path(tmp_path, monkeypatch):
    """Ensure relative -m paths (e.g., -m 'WhatsApp') still work as before."""
    source = tmp_path / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir()
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    monkeypatch.chdir(tmp_path)
    args = _make_args(
        media="WhatsApp",
        output=str(output),
        move_media=False,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"


def test_handle_media_directory_skips_when_destination_actually_exists(tmp_path, caplog):
    """Verify the skip logic still triggers when <output>/WhatsApp genuinely exists."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    existing_dest = output / "WhatsApp"

    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("new_media")
    existing_dest.mkdir(parents=True)
    (existing_dest / "photo.jpg").write_text("old_media")

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
    )

    with caplog.at_level(logging.INFO):
        handle_media_directory(args)

    assert "already exists in output directory" in caplog.text
    assert (existing_dest / "photo.jpg").read_text() == "old_media"


def test_handle_media_directory_moves_absolute_media_path(tmp_path):
    """Verify move_media=True moves the folder and removes the source."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=True,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"
    assert not source.exists()


def _make_args(**overrides):
    args = setup_argument_parser().parse_args([])
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_handle_media_directory_no_copy_keeps_media_out_of_output(tmp_path):
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
        no_copy=True,
    )

    handle_media_directory(args)

    assert (source / "photo.jpg").read_text() == "media"
    assert not (output / "WhatsApp").exists()


def test_handle_media_directory_move_media_overrides_no_copy(tmp_path):
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=True,
        no_copy=True,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"
    assert not source.exists()


def test_no_copy_argument_is_available():
    args = setup_argument_parser().parse_args(["--no-copy"])

    assert args.no_copy is True


def test_contact_database_folder_errors(tmp_path, capsys):
    parser = setup_argument_parser()
    args = parser.parse_args(["-i", "--wa", str(tmp_path)])
    with pytest.raises(SystemExit):
        validate_args(parser, args)
    assert "--wa takes the path to the database file" in capsys.readouterr().err


def test_handle_media_directory_separated_media_skips_original_tree(tmp_path):
    """In separated mode only the referenced folders are copied (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message").mkdir()
    (source / "Message" / "photo.jpg").write_text("original tree media")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    (source / "thumbnails").mkdir()
    (source / "thumbnails" / "abc.png").write_text("thumbnail")
    (source / "vCards").mkdir()
    (source / "vCards" / "Alice.vcf").write_text("vcard")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert (dest / "thumbnails" / "abc.png").read_text() == "thumbnail"
    assert (dest / "vCards" / "Alice.vcf").read_text() == "vcard"
    assert not (dest / "Message").exists()


def test_handle_media_directory_separated_media_refreshes_existing_output(tmp_path):
    """Re-runs refresh generated folders even when <OUTPUT>/<MEDIA> exists (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("fresh")
    (source / "vCards").mkdir()
    (source / "vCards" / "Alice.vcf").write_text("fresh vcard")

    existing_dest = output / "WhatsApp"
    existing_dest.mkdir(parents=True)
    (existing_dest / "separated" / "Alice").mkdir(parents=True)
    (existing_dest / "separated" / "Alice" / "img.jpg").write_text("stale")
    (existing_dest / "vCards").mkdir()
    (existing_dest / "vCards" / "Alice.vcf").write_text("stale vcard")

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    assert (existing_dest / "separated" / "Alice" / "img.jpg").read_text() == "fresh"
    assert (existing_dest / "vCards" / "Alice.vcf").read_text() == "fresh vcard"


def test_handle_media_directory_separated_media_ios_folders(tmp_path):
    """iOS exports reference separated/, Media/Profile/ and Message/vCards/ (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message" / "Media").mkdir(parents=True)
    (source / "Message" / "Media" / "notes.txt").write_text("original tree media")
    (source / "Message" / "vCards").mkdir()
    (source / "Message" / "vCards" / "Alice.vcf").write_text("vcard")
    (source / "Media" / "Profile").mkdir(parents=True)
    (source / "Media" / "Profile" / "Photo.jpg").write_text("avatar")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=True,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert (dest / "Media" / "Profile" / "Photo.jpg").read_text() == "avatar"
    assert (dest / "Message" / "vCards" / "Alice.vcf").read_text() == "vcard"
    assert not (dest / "Message" / "Media").exists()


def test_handle_media_directory_separated_media_missing_folder_tolerated(tmp_path):
    """A missing generated folder is skipped instead of failing the export (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert not (dest / "vCards").exists()


def test_handle_media_directory_move_media_wins_over_separated_media(tmp_path):
    """--move-media still moves the complete folder, even in separated mode (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message").mkdir()
    (source / "Message" / "photo.jpg").write_text("media")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = _make_args(
        media=str(source),
        output=str(output),
        move_media=True,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "Message" / "photo.jpg").read_text() == "media"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert not source.exists()


def test_separated_media_copies_only_referenced_subdirs(tmp_path: Path):
    media_dir = tmp_path / "WhatsApp"
    (media_dir / "Media" / "WhatsApp Images").mkdir(parents=True)
    (media_dir / "Media" / "WhatsApp Images" / "raw.jpg").write_bytes(b"raw")
    (media_dir / "separated" / "Alice").mkdir(parents=True)
    (media_dir / "separated" / "Alice" / "img.jpg").write_bytes(b"sep")
    (media_dir / "thumbnails").mkdir(parents=True)
    (media_dir / "thumbnails" / "t.png").write_bytes(b"thumb")
    (media_dir / "vCards").mkdir(parents=True)
    (media_dir / "vCards" / "a.vcf").write_text("BEGIN:VCARD", encoding="utf-8")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    args = _make_args(
        media=str(media_dir),
        output=str(out_dir),
        separate_media=True,
        move_media=False,
    )
    handle_media_directory(args)

    assert (out_dir / "WhatsApp" / "separated" / "Alice" / "img.jpg").is_file()
    assert (out_dir / "WhatsApp" / "thumbnails" / "t.png").is_file()
    assert (out_dir / "WhatsApp" / "vCards" / "a.vcf").is_file()
    assert not (out_dir / "WhatsApp" / "Media" / "WhatsApp Images" / "raw.jpg").exists()



def test_handle_media_directory_separated_media_already_in_output(tmp_path, monkeypatch):
    """-m WhatsApp -o . : the media directory is the output's, nothing is copied onto itself."""
    media = tmp_path / "WhatsApp"
    (media / "separated" / "Alice").mkdir(parents=True)
    (media / "separated" / "Alice" / "img.jpg").write_text("media")
    (media / "vCards").mkdir()
    (media / "vCards" / "Alice.vcf").write_text("vcard")

    monkeypatch.chdir(tmp_path)
    args = _make_args(
        media="WhatsApp",
        output=".",
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    assert (media / "separated" / "Alice" / "img.jpg").read_text() == "media"
    assert (media / "vCards" / "Alice.vcf").read_text() == "vcard"

# Media timestamps

"""--embed-exif without --create-separated-media processes each file in place."""


def windows_fromtimestamp(timestamp, tz=None):
    """Mimic Windows: datetime.fromtimestamp rejects negative timestamps."""
    if timestamp < 0:
        raise OSError(22, "Invalid argument")
    return datetime.fromtimestamp(timestamp, tz)


def test_in_place_does_not_copy_onto_itself(tmp_path):
    photo = tmp_path / "IMG-20240101-WA0001.jpg"
    photo.write_bytes(b"not really a jpeg")
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True) as embed:
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(photo), 1704067200, Timing(0), embed_exif=True, rename_media=False)
    assert final == str(photo)
    assert photo.read_bytes() == b"not really a jpeg"
    embed.assert_called_once_with(str(photo), 1704067200, timezone.utc)


def test_copy_to_another_path_still_copies(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    dest = tmp_path / "sep" / "a.jpg"
    dest.parent.mkdir()
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True):
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(dest), 1704067200, Timing(0), embed_exif=True, rename_media=False)
    assert final == str(dest) and dest.read_bytes() == b"x" and photo.exists()


@pytest.mark.parametrize("timestamp", [None, 0, -2064145.68])
def test_unusable_timestamps_skip_the_timestamp_operations(tmp_path, timestamp):
    """Missing and pre-epoch timestamps (#75/#19) copy without renaming or EXIF."""
    photo = tmp_path / "IMG-1.jpg"
    photo.write_bytes(b"x")
    dest = tmp_path / "sep" / "IMG-1.jpg"
    dest.parent.mkdir()
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True) as embed:
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(dest), timestamp, Timing(0), embed_exif=True, rename_media=True)
    assert final == str(dest) and dest.read_bytes() == b"x"
    embed.assert_not_called()


def test_valid_timestamp_renames_the_file(tmp_path):
    photo = tmp_path / "IMG-1.jpg"
    photo.write_bytes(b"x")
    final = media_timestamp.process_media_with_timestamp(
        str(photo), str(photo), 1704067200, Timing(0), embed_exif=False, rename_media=True)
    assert final == str(tmp_path / "2024-01-01_00-00-00_IMG-1.jpg")


@pytest.mark.parametrize("fmt, expected", [
    (media_timestamp.TimestampFormat.FILENAME, "1970-01-01_00-00-00"),
    (media_timestamp.TimestampFormat.EXIF, "1970:01:01 00:00:00"),
])
def test_formatters_fall_back_to_the_epoch_for_out_of_range_values(fmt, expected):
    # Millisecond-scale values are out of fromtimestamp's range on every platform.
    assert media_timestamp.format_timestamp(1672531200000, timezone.utc, fmt) == expected


def test_formatters_render_pre_epoch_timestamps_on_posix():
    # POSIX happily renders negative timestamps (here in UTC); Windows instead
    # raises OSError 22, which the next test covers through the epoch fallback.
    if sys.platform == "win32":
        pytest.skip("Windows raises OSError 22 for negative timestamps")
    assert media_timestamp.format_timestamp(
        -2064145.68, timezone.utc, media_timestamp.TimestampFormat.FILENAME
    ) == "1969-12-08_02-37-34"
    assert media_timestamp.format_timestamp(
        -2064145.68, timezone.utc, media_timestamp.TimestampFormat.EXIF
    ) == "1969:12:08 02:37:34"


def test_formatters_survive_the_windows_oserror():
    with patch.object(media_timestamp, "datetime",
                      SimpleNamespace(fromtimestamp=windows_fromtimestamp)):
        assert media_timestamp.format_timestamp(
            -2064145.68, timezone.utc, media_timestamp.TimestampFormat.FILENAME
        ) == "1970-01-01_00-00-00"
        assert media_timestamp.format_timestamp(
            -2064145.68, timezone.utc, media_timestamp.TimestampFormat.EXIF
        ) == "1970:01:01 00:00:00"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="TZ environment variable requires time.tzset")
@pytest.mark.parametrize("options, winter, summer", [
    ([], "2025-01-05 09:02:00", "2025-07-06 00:30:00"),
    (["--time-offset", "0"], "2025-01-05 09:02:00", "2025-07-06 00:30:00"),
    (["--time-offset", "5"], "2025-01-05 13:02:00", "2025-07-06 03:30:00"),
    (["--time-offset", "-3"], "2025-01-05 05:02:00", "2025-07-05 19:30:00"),
])
def test_media_timestamps_use_the_same_zone_as_the_messages(tmp_path, monkeypatch, options, winter, summer):
    """Without --time-offset (or with 0) both follow the local zone, including its daylight saving time."""
    args = exporter_main.setup_argument_parser().parse_args(["-a", *options])
    args.db = str(tmp_path / "msgstore.db")
    Path(args.db).touch()
    with patch.object(exporter_main, "android_handler") as handler:
        exporter_main.process_messages(args, ChatCollection())
    timing = handler.messages.call_args.args[3]
    media_timing = handler.media.call_args.args[-1]
    media_tz = media_timing.tz

    monkeypatch.setenv("TZ", "CET-1CEST,M3.5.0,M10.5.0/3")
    time.tzset()
    try:
        for timestamp, expected in ((1736064120, winter), (1751754600, summer)):
            assert timing.format_timestamp(timestamp, "%Y-%m-%d %H:%M:%S") == expected
            assert media_timestamp.format_timestamp(
                timestamp, media_tz, media_timestamp.TimestampFormat.FILENAME
            ) == expected.replace(" ", "_").replace(":", "-")
            assert media_timestamp.format_timestamp(
                timestamp, media_tz, media_timestamp.TimestampFormat.EXIF
            ) == expected.replace("-", ":")
    finally:
        monkeypatch.undo()
        time.tzset()
