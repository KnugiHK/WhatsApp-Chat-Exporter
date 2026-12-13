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
