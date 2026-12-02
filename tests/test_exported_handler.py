import pytest
from datetime import datetime
from Whatsapp_Chat_Exporter import exported_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection



def test_unrecognized_format_raises_instead_of_hanging(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text("12/03/2024, 09:15:22 Alice: hi\n", encoding="utf8")

    with pytest.raises(ValueError, match="Line 1"):
        exported_handler.messages(str(chat_file), ChatCollection())


def test_continuation_line_with_dash(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: Which flight should we take?\n"
        "Option A - leaves at 7\n"
        "12/03/2024, 09:17 - Bob: B for sure\n",
        encoding="utf8",
    )

    data = exported_handler.messages(str(chat_file), ChatCollection(), assume_first_as_me=True)

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert "Option A - leaves at 7" in messages[0].data


def test_trailing_newline_is_not_rendered_as_line_break(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: hello\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.data == " hello"


def test_empty_message_line_is_ignored(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice:\n"
        "12/03/2024, 09:17 - Bob: Hello\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].data.strip() == "Hello"


def test_ios_metadata_with_contact_prefix_is_not_a_user_message(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[30/5/2026, 9:51:50\u202fPM] Ching: \u200eMessages and calls are "
        "end-to-end encrypted. Only people in this chat can read, listen to, "
        "or share them.\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.meta is True
    assert message.from_me is False
    assert message.data == (
        "\u200eMessages and calls are end-to-end encrypted. Only people in this "
        "chat can read, listen to, or share them."
    )


def test_ios_english_12h_and_24h_messages(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[30/5/2026, 9:51:50\u202fPM] Ching: Hi, this is a message\n"
        "[30/5/2026, 22:05:10] Alice: Replying in 24h format\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    chat = data.get_chat("ExportedChat")
    messages = list(chat.values())
    assert len(messages) == 2
    assert chat.name == "Alice"

    assert messages[0].from_me is True
    assert messages[0].time == "21:51"
    assert messages[0].timestamp == datetime(2026, 5, 30, 21, 51, 50).timestamp()
    assert messages[0].data.strip() == "Hi, this is a message"

    assert messages[1].from_me is False
    assert messages[1].time == "22:05"
    assert messages[1].timestamp == datetime(2026, 5, 30, 22, 5, 10).timestamp()
    assert messages[1].data.strip() == "Replying in 24h format"


def test_ios_chinese_am_pm_messages(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[30/5/2026 上午9:05:01] Ching: Good morning\n"
        "[30/5/2026 下午9:51:49] Alice: Good evening\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert messages[0].time == "09:05"
    assert messages[0].timestamp == datetime(2026, 5, 30, 9, 5, 1).timestamp()
    assert messages[1].time == "21:51"
    assert messages[1].timestamp == datetime(2026, 5, 30, 21, 51, 49).timestamp()


def test_ios_leading_ltr_mark_is_parsed(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "\u200e[30/5/2026, 9:51:50 PM] Ching: Message with leading LTR mark\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].data.strip() == "Message with leading LTR mark"


def test_ios_continuation_line_with_brackets(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[30/5/2026, 9:51:50 PM] Ching: Here is a note\n"
        "[not a timestamp] still part of the same message\n"
        "[30/5/2026, 9:52:00 PM] Alice: Got it\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert "[not a timestamp] still part of the same message" in messages[0].data


def test_pluggable_ios_timestamp_parsers(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[2026/05/30 21:51:50] Ching: Custom locale timestamp\n",
        encoding="utf8",
    )

    def failing_parser(text):
        raise ValueError("not my format")

    def none_parser(text):
        return None

    def parse_ymd(text):
        return datetime.strptime(text, "%Y/%m/%d %H:%M:%S")

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=[failing_parser, none_parser, parse_ymd],
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].timestamp == datetime(2026, 5, 30, 21, 51, 50).timestamp()
    assert messages[0].time == "21:51"
    assert messages[0].data.strip() == "Custom locale timestamp"


def test_ios_unrecognized_timestamp_raises_value_error(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[2026/05/30 21:51:50] Ching: Unsupported without custom parser\n",
        encoding="utf8",
    )

    with pytest.raises(ValueError, match="Line 1"):
        exported_handler.messages(str(chat_file), ChatCollection())