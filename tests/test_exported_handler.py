import pytest
from datetime import datetime
from Whatsapp_Chat_Exporter import exported_handler
from Whatsapp_Chat_Exporter import __main__ as exporter_cli
from Whatsapp_Chat_Exporter.data_model import ChatCollection, Message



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


def test_ios_timestamp_format_string(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[2026/05/30 21:51:50] Ching: First custom timestamp\n"
        "[2026/05/30 21:52:50] Alice: Second custom timestamp\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers="%Y/%m/%d %H:%M:%S",
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert messages[0].timestamp == datetime(2026, 5, 30, 21, 51, 50).timestamp()
    assert messages[1].timestamp == datetime(2026, 5, 30, 21, 52, 50).timestamp()
    assert [message.data.strip() for message in messages] == [
        "First custom timestamp",
        "Second custom timestamp",
    ]


def test_ios_timestamp_parser_generator_is_reused_for_each_message(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[18/12/2026, 12:01:00 PM] Alice: second\n",
        encoding="utf8",
    )
    parsers = (
        parser
        for parser in [
            lambda text: datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p"),
        ]
    )

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=parsers,
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert [message.data.strip() for message in messages] == ["first", "second"]


def test_ios_timestamp_parser_generator_survives_leading_non_matching_line(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "\n"
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[18/12/2026, 12:01:00 PM] Alice: second\n",
        encoding="utf8",
    )
    parsers = (
        parser
        for parser in [
            lambda text: datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p"),
        ]
    )

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=parsers,
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert [message.data.strip() for message in messages] == ["first", "second"]


def test_ios_timestamp_parser_does_not_switch_format_after_match(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[2026-12-18 12:01:00] Alice: second\n",
        encoding="utf8",
    )
    parsers = [
        lambda text: datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p"),
        lambda text: datetime.strptime(text, "%Y-%m-%d %H:%M:%S"),
    ]

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=parsers,
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert "[2026-12-18 12:01:00] Alice: second" in messages[0].data


def test_ios_timestamp_parser_treats_none_return_as_continuation_after_match(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[2026-12-18 12:01:00] Alice: second\n",
        encoding="utf8",
    )

    def first_only_parser(text):
        try:
            return datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p")
        except ValueError:
            return None

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=[first_only_parser],
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert "[2026-12-18 12:01:00] Alice: second" in messages[0].data


def test_ios_timestamp_parser_locks_in_first_matching_parser(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[18/12/2026, 12:01:00 PM] Alice: second\n"
        "[18/12/2026, 12:02:00 PM] Alice: third\n",
        encoding="utf8",
    )
    calls = {"non_matching": 0, "matching": 0}

    def non_matching(text):
        calls["non_matching"] += 1
        raise ValueError("not this format")

    def matching(text):
        calls["matching"] += 1
        return datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p")

    data = exported_handler.messages(
        str(chat_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=[non_matching, matching],
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 3
    assert calls["non_matching"] == 1
    assert calls["matching"] == 3


def test_ios_timestamp_parser_does_not_leak_across_separate_files(tmp_path):
    """Verify matched iOS parser state is scoped per messages() call.

    Guards against future multi-file or refactoring changes accidentally
    sharing/caching the locked-in parser across files with different formats.
    """
    first_file = tmp_path / "chat_dmy.txt"
    first_file.write_text(
        "[18/12/2026, 12:00:00 PM] Alice: first\n"
        "[18/12/2026, 12:01:00 PM] Alice: second\n",
        encoding="utf8",
    )
    second_file = tmp_path / "chat_iso.txt"
    second_file.write_text(
        "[2026-12-18 12:00:00] Bob: third\n"
        "[2026-12-18 12:01:00] Bob: fourth\n",
        encoding="utf8",
    )
    parsers = (
        lambda text: datetime.strptime(text, "%d/%m/%Y, %I:%M:%S %p"),
        lambda text: datetime.strptime(text, "%Y-%m-%d %H:%M:%S"),
    )

    first_data = exported_handler.messages(
        str(first_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=parsers,
    )
    second_data = exported_handler.messages(
        str(second_file),
        ChatCollection(),
        assume_first_as_me=True,
        ios_timestamp_parsers=parsers,
    )

    first_messages = list(first_data.get_chat("ExportedChat").values())
    second_messages = list(second_data.get_chat("ExportedChat").values())
    assert [m.data.strip() for m in first_messages] == ["first", "second"]
    assert [m.data.strip() for m in second_messages] == ["third", "fourth"]


def test_ios_unrecognized_timestamp_raises_value_error(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[2026/05/30 21:51:50] Ching: Unsupported without custom parser\n",
        encoding="utf8",
    )

    with pytest.raises(ValueError, match="Line 1"):
        exported_handler.messages(str(chat_file), ChatCollection())


def test_android_system_message_without_colon(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:15 - Messages and calls are end-to-end encrypted.\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.meta is True
    assert message.from_me is False
    assert message.data.strip() == "Messages and calls are end-to-end encrypted."


def test_media_omitted_message(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: <Media omitted>\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.data == "The media is omitted in the chat"
    assert message.mime == "media"
    assert message.meta is True


def test_attached_file_existing_known_mime(tmp_path):
    attachment = tmp_path / "photo.jpg"
    attachment.write_bytes(b"fake image bytes")
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: photo.jpg (file attached)\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.media is True
    assert message.data == str(attachment)
    assert message.mime == "image/jpeg"


def test_attached_file_existing_unknown_mime_falls_back_to_octet_stream(tmp_path):
    attachment = tmp_path / "archive.unknownext123"
    attachment.write_bytes(b"binary data")
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: archive.unknownext123 (file attached)\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.media is True
    assert message.data == str(attachment)
    assert message.mime == "application/octet-stream"


def test_attached_file_missing(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: missing.jpg (file attached)\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.media is True
    assert message.data == "The media is missing"
    assert message.mime == "media"
    assert message.meta is True


def test_continuation_line_sets_caption_for_media_message(tmp_path):
    attachment = tmp_path / "photo.jpg"
    attachment.write_bytes(b"fake image bytes")
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: photo.jpg (file attached)\n"
        "Sunset at the beach\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].media is True
    assert messages[0].caption == "Sunset at the beach"


def test_multiline_caption_keeps_every_line(tmp_path):
    attachment = tmp_path / "photo.jpg"
    attachment.write_bytes(b"fake image bytes")
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: photo.jpg (file attached)\n"
        "Sunset at the beach\n"
        "\n"
        "Taken yesterday\n"
        "12/03/2024, 09:17 - Bob: Nice\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 2
    assert messages[0].caption == "Sunset at the beach\n\nTaken yesterday"


def _read_ios_chat(tmp_path, *lines):
    chat_file = tmp_path / "_chat.txt"
    chat_file.write_text("".join(f"{line}\n" for line in lines), encoding="utf8")
    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )
    return list(data.get_chat("ExportedChat").values())


@pytest.mark.parametrize("line, file_name", [
    ("\u200e[30/5/2026, 9:51:50\u202fPM] Alice: \u200e<attached: 00000012-PHOTO.jpg>",
     "00000012-PHOTO.jpg"),
    ("\u200e[30/5/2026, 21:51:50] Alice: \u200e<anexado: 00000012-PHOTO.jpg>",
     "00000012-PHOTO.jpg"),
    ("\u200e[30/5/2026 下午9:51:50] Alice:\u200e<附件：00000012-PHOTO.jpg>",
     "00000012-PHOTO.jpg"),
    ("\u200e[30/5/2026, 21:51:50] Alice: \u200e<attached: 00000013-My holiday photo.jpg>",
     "00000013-My holiday photo.jpg"),
])
def test_ios_attached_file(tmp_path, line, file_name):
    attachment = tmp_path / file_name
    attachment.write_bytes(b"fake image bytes")

    message, = _read_ios_chat(tmp_path, line)

    assert message.media is True
    assert message.meta is False
    assert message.from_me is True
    assert message.data == str(attachment)
    assert message.mime == "image/jpeg"
    assert message.caption is None


def test_ios_attached_file_missing(tmp_path):
    message, = _read_ios_chat(
        tmp_path,
        "\u200e[30/5/2026, 21:51:50] Alice: Sunset \u200e<attached: 00000012-PHOTO.jpg>",
    )

    assert message.media is True
    assert message.from_me is True
    assert message.data == "The media is missing"
    assert message.mime == "media"
    assert message.meta is True
    assert message.caption == "Sunset"


@pytest.mark.parametrize("caption_lines, expected", [
    (["Sunset at the beach"], "Sunset at the beach"),
    (["Sunset at the beach", "", "Taken yesterday"],
     "Sunset at the beach\n\nTaken yesterday"),
    (["Report.pdf • \u200e2 pages"], "Report.pdf • 2 pages"),
])
def test_ios_attached_file_caption(tmp_path, caption_lines, expected):
    attachment = tmp_path / "00000012-PHOTO.jpg"
    attachment.write_bytes(b"fake image bytes")
    caption = "\n".join(caption_lines)

    messages = _read_ios_chat(
        tmp_path,
        f"\u200e[30/5/2026, 21:51:50] Alice: {caption} \u200e<attached: {attachment.name}>",
        "[30/5/2026, 21:52:00] Bob: Nice",
    )

    assert len(messages) == 2
    assert messages[0].media is True
    assert messages[0].data == str(attachment)
    assert messages[0].caption == expected
    assert messages[1].data == " Nice"


@pytest.mark.parametrize("text", [
    "<attached: 00000012-PHOTO.jpg>",
    "\u200e<attached: ../00000012-PHOTO.jpg>",
    "\u200eimage omitted",
    "Hello \u200e<This message was edited>",
])
def test_ios_other_text_is_not_an_attachment(tmp_path, text):
    message, = _read_ios_chat(tmp_path, f"[30/5/2026, 21:51:50] Alice: {text}")

    assert message.media is False
    assert message.data.strip() == text


def test_multiple_continuation_lines_append_with_br(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: Line 1\n"
        "Line 2\n"
        "Line 3\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].data == " Line 1<br>Line 2<br>Line 3"


def test_leading_blank_lines_before_first_message_are_ignored(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "\n"
        "   \n"
        "12/03/2024, 09:16 - Alice: Hello\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    messages = list(data.get_chat("ExportedChat").values())
    assert len(messages) == 1
    assert messages[0].data == " Hello"


def test_user_identification_prompt_yes(tmp_path, monkeypatch):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: Hi\n"
        "12/03/2024, 09:17 - Bob: Hello\n",
        encoding="utf8",
    )
    monkeypatch.setattr("builtins.input", lambda _: "y")

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=False
    )

    chat = data.get_chat("ExportedChat")
    messages = list(chat.values())
    assert chat.name == "Bob"
    assert messages[0].from_me is True
    assert messages[1].from_me is False


def test_user_identification_prompt_no_infers_you_from_other_sender(tmp_path, monkeypatch):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: Hi\n"
        "12/03/2024, 09:17 - Alice: Are you there?\n"
        "12/03/2024, 09:18 - Bob: Yes!\n",
        encoding="utf8",
    )
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return "n"

    monkeypatch.setattr("builtins.input", fake_input)

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=False
    )

    chat = data.get_chat("ExportedChat")
    messages = list(chat.values())
    assert len(prompts) == 1
    assert chat.name == "Alice"
    assert messages[0].from_me is False
    assert messages[1].from_me is False
    assert messages[2].from_me is True


GROUP_CHAT = (
    '12/03/2024, 09:15 - Alice created group "Trip"\n'
    "12/03/2024, 09:16 - Alice: Who books the hotel?\n"
    "12/03/2024, 09:17 - Bob: I can\n"
    "12/03/2024, 09:18 - Carol: Thanks\n"
    "12/03/2024, 09:19 - Dave: I'll drive\n"
    "12/03/2024, 09:20 - Bob: Booked\n"
)


@pytest.mark.parametrize("answers, expected", [
    (["y"], [None, "Bob", "Carol", "Dave", "Bob"]),
    (["n", "3"], ["Alice", "Bob", "Carol", None, "Bob"]),
    (["n", "", "x", "4", "1"], ["Alice", None, "Carol", "Dave", None]),
    (["n", "0"], ["Alice", "Bob", "Carol", "Dave", "Bob"]),
])
def test_group_chat_keeps_who_sent_each_message(tmp_path, monkeypatch, answers, expected):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(GROUP_CHAT, encoding="utf8")
    remaining = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _: next(remaining))

    chat = exported_handler.messages(str(chat_file), ChatCollection()).get_chat("ExportedChat")

    notice, *messages = chat.values()
    assert chat.name is None
    assert notice.meta is True
    assert notice.sender is None
    assert [msg.sender for msg in messages] == expected
    assert [msg.from_me for msg in messages] == [sender is None for sender in expected]
    assert list(remaining) == []


def test_group_chat_assume_first_as_me_does_not_ask(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(GROUP_CHAT, encoding="utf8")

    chat = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    ).get_chat("ExportedChat")

    assert [msg.sender for msg in chat.values()] == [None, None, "Bob", "Carol", "Dave", "Bob"]


def test_system_message_with_a_time_is_not_a_sender(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "12/03/2024, 09:16 - Alice: Hi\n"
        "12/03/2024, 09:17 - Missed voice call at 09:17\n"
        "12/03/2024, 09:18 - Bob: Hello\n",
        encoding="utf8",
    )

    chat = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    ).get_chat("ExportedChat")

    messages = list(chat.values())
    assert chat.name == "Bob"
    assert messages[1].meta is True
    assert messages[1].data.strip() == "Missed voice call at 09:17"
    assert [msg.sender for msg in messages] == [None, None, None]


def test_prompt_for_user_identification_retries_until_valid(monkeypatch):
    answers = iter(["invalid", "", "Y"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert exported_handler.prompt_for_user_identification("Alice") == "Alice"

    answers = iter(["x", "N"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert exported_handler.prompt_for_user_identification("Alice") == ""


def test_ios_non_breaking_space_in_timestamp(tmp_path):
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(
        "[30/5/2026, 9:51:50\u00a0PM] Ching: Hi\n",
        encoding="utf8",
    )

    data = exported_handler.messages(
        str(chat_file), ChatCollection(), assume_first_as_me=True
    )

    message = next(iter(data.get_chat("ExportedChat").values()))
    assert message.timestamp == datetime(2026, 5, 30, 21, 51, 50).timestamp()
    assert message.time == "21:51"


def test_process_message_content_handles_crlf():
    msg = Message(
        from_me=True,
        timestamp=0,
        time="00:00",
        key_id=0,
        received_timestamp=None,
        read_timestamp=None,
    )

    exported_handler.process_message_content(msg, " line1\r\nline2\r\n", "chat.txt")

    assert msg.data == " line1<br>line2"