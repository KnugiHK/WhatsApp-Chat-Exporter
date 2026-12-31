#!/usr/bin/python3

import os
import logging
from datetime import datetime
from mimetypes import MimeTypes
from tqdm import tqdm
from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device, convert_time_unit


def _parse_ios_attachment(content: str) -> tuple[str, str | None]:
    """Extract (caption, filename) from an iOS attachment marker at the end of a message.

    Matches markers like '\u200e<attached: photo.jpg>' or '\u200e<附件：photo.jpg>'.
    Returns (content, None) if no valid attachment marker is present.
    """
    if "\u200e<" not in content:
        return content, None

    trimmed = content.rstrip()
    if not trimmed.endswith(">"):
        return content, None

    marker_idx = trimmed.rfind("\u200e<")
    inner = trimmed[marker_idx + 2 : -1]
    if "<" in inner:
        return content, None

    ascii_colon = inner.find(":")
    full_colon = inner.find("：")
    if ascii_colon == -1:
        sep_idx = full_colon
    elif full_colon == -1:
        sep_idx = ascii_colon
    else:
        sep_idx = ascii_colon if ascii_colon < full_colon else full_colon

    if sep_idx <= 0:
        return content, None

    filename = inner[sep_idx + 1 :].strip()
    if not filename or "/" in filename or "\\" in filename:
        return content, None

    return content[:marker_idx], filename


def _normalize_spaces(text):
    return text.replace("\u202f", " ").replace("\u00a0", " ").strip()


def _parse_ios_en_timestamp(text):
    normalized = _normalize_spaces(text)
    for fmt in ("%d/%m/%Y, %I:%M:%S %p", "%d/%m/%Y, %H:%M:%S"):
        try:
            return datetime.strptime(normalized, fmt)
        except ValueError:
            continue
    return None


def _parse_ios_zh_timestamp(text):
    normalized = _normalize_spaces(text)
    if "上午" in normalized:
        normalized = normalized.replace("上午", "AM", 1)
    elif "下午" in normalized:
        normalized = normalized.replace("下午", "PM", 1)
    else:
        return None
    return datetime.strptime(normalized, "%d/%m/%Y %p%I:%M:%S")


# Pluggable iOS timestamp parsers: each takes the string inside [...]
# and returns a datetime (or returns None / raises ValueError if unmatched).
# See https://github.com/KnugiHK/WhatsApp-Chat-Exporter/wiki/Exported-Chat
# for guidelines on how to add custom parsers for other languages or formats.
IOS_TIMESTAMP_PARSERS = (
    _parse_ios_en_timestamp,
    _parse_ios_zh_timestamp,
)


def _parse_ios_timestamp(text, parsers):
    for parser in parsers:
        try:
            dt = parser(text)
            if dt is not None:
                return dt, parser
        except ValueError:
            continue
    return None, None


def _parse_line(line, ios_timestamp_parsers=None, matched_ios_parser=None):
    """
    Parse a message header line for Android or iOS exported formats.

    Returns:
        Tuple of ((datetime, content) or None, matched_ios_parser).
    """
    # Android format: "12/11/2026, 16:18 - Ching: Hi"
    parts = line.split(" - ", 1)
    if len(parts) > 1:
        try:
            return (datetime.strptime(parts[0], "%d/%m/%Y, %H:%M"), parts[1]), matched_ios_parser
        except ValueError:
            pass

    # iOS format: "[2/12/2026, 4:18:50 PM] Ching: Hi"
    stripped = line.lstrip("\u200e")
    if stripped.startswith("["):
        ios_parts = stripped[1:].split("] ", 1)
        if len(ios_parts) > 1:
            timestamp_text, content = ios_parts
            if matched_ios_parser is not None:
                parsers = (matched_ios_parser,)
            elif ios_timestamp_parsers is None:
                parsers = IOS_TIMESTAMP_PARSERS
            else:
                parsers = ios_timestamp_parsers

            dt, parser = _parse_ios_timestamp(timestamp_text, parsers)
            if dt is not None:
                return (dt, content), parser
            return None, matched_ios_parser

    return None, matched_ios_parser


def messages(path, data, assume_first_as_me=False, ios_timestamp_parsers=None):
    """
    Extracts messages from an exported WhatsApp chat file.

    Args:
        path: Path to the exported chat file
        data: Data container object to store the parsed chat
        assume_first_as_me: If True, assumes the first message is sent from the user without asking
        ios_timestamp_parsers: Optional strptime format string or iterable of
            callables to parse iOS timestamps

    Returns:
        Updated data container with extracted messages
    """
    # Create a new chat in the data container
    chat = data.add_chat("ExportedChat", ChatStore(Device.EXPORTED))
    you = ""  # Will store the username of the current user
    # Flag to track if user identification has been done
    user_identification_done = False
    if isinstance(ios_timestamp_parsers, str):
        timestamp_format = ios_timestamp_parsers
        ios_timestamp_parsers = (
            lambda text: datetime.strptime(text, timestamp_format),
        )
    elif ios_timestamp_parsers is not None:
        ios_timestamp_parsers = tuple(ios_timestamp_parsers)
    matched_ios_parser = None

    # First pass: count total lines for progress reporting
    with open(path, encoding="utf8") as file:
        total_row_number = sum(1 for _ in file)

    # Second pass: process the messages
    with open(path, encoding="utf8") as file:
        with tqdm(total=total_row_number, desc="Processing messages & media", unit="msg&media", leave=False) as pbar:
            for index, line in enumerate(file):
                you, user_identification_done, matched_ios_parser = process_line(
                    line, index, chat, path, you,
                    assume_first_as_me, user_identification_done,
                    ios_timestamp_parsers=ios_timestamp_parsers,
                    matched_ios_parser=matched_ios_parser
                )
                pbar.update(1)
            total_time = pbar.format_dict['elapsed']
    resolve_senders(chat, you)
    logging.info(
        f"Processed {total_row_number} messages & media in {convert_time_unit(total_time)}")

    return data


def process_line(line, index, chat, file_path, you, assume_first_as_me,
                 user_identification_done, ios_timestamp_parsers=None,
                 matched_ios_parser=None):
    """
    Process a single line from the chat file

    Returns:
        Tuple of (updated_you_value, updated_user_identification_done_flag, matched_ios_parser)
    """
    parsed, matched_ios_parser = _parse_line(
        line,
        ios_timestamp_parsers=ios_timestamp_parsers,
        matched_ios_parser=matched_ios_parser,
    )

    # Check if this is a new message (has timestamp format). A continuation
    # line can contain " - " or "] " too.
    if parsed is not None:
        dt, content = parsed
        you, user_identification_done = process_new_message(
            dt, content, index, chat, you, file_path,
            assume_first_as_me, user_identification_done
        )
    else:
        # This is a continuation of the previous message
        process_message_continuation(line, index, chat, file_path)

    return you, user_identification_done, matched_ios_parser


def process_new_message(dt, content, index, chat, you, file_path,
                        assume_first_as_me, user_identification_done):
    """
    Process a line that contains a new message

    Returns:
        Tuple of (updated_you_value, updated_user_identification_done_flag)
    """
    # Create a new message
    msg = Message(
        from_me=False,  # Will be updated later if needed
        timestamp=dt.timestamp(),
        time=dt.strftime("%H:%M"),
        key_id=index,
        received_timestamp=None,
        read_timestamp=None
    )

    # Check if this is a system message
    # On Android, it check if the message is not in the "name:message" format
    # On iOS, exports can prefix system messages with a contact name. The left-to-
    # right mark distinguishes these notices from regular "name: message" lines.
    is_metadata = ":" not in content
    if not is_metadata:
        name, message = content.split(":", 1)
        if message.strip() and not message.startswith((" ", "\u200e")):
            # The colon does not follow a name, e.g. it is part of a time
            is_metadata = True
        if message.lstrip().startswith("\u200e") and _parse_ios_attachment(message)[1] is None:
            content = message.strip()
            is_metadata = True
        if message.strip() == "":
            # System message with no content, possibly indicating grouped photos.
            return you, user_identification_done

    if is_metadata:
        msg.data = content
        msg.meta = True
    else:
        # Process user message
        # Handle user identification
        if you == "":
            if chat.name is None:
                # First sender identification
                if not user_identification_done:
                    if not assume_first_as_me:
                        # Ask only once if this is the user
                        you = prompt_for_user_identification(name)
                        user_identification_done = True
                    else:
                        you = name
                        user_identification_done = True
            else:
                # If we know the chat name, anyone else must be "you"
                if name != chat.name:
                    you = name

        # Set the chat name if needed
        if chat.name is None and name != you:
            chat.name = name

        # Determine if this message is from the current user
        msg.from_me = (name == you)
        msg.sender = name  # Only kept in a group chat, see resolve_senders

        # Process message content
        process_message_content(msg, message, file_path)

    chat.add_message(index, msg)
    return you, user_identification_done


def process_message_content(msg, message, file_path):
    """Process and set the content of a message based on its type"""
    caption, attached_file = _parse_ios_attachment(message)
    if attached_file is not None:
        process_ios_attachment(msg, caption, attached_file, file_path)
    elif "<Media omitted>" in message:
        msg.data = "The media is omitted in the chat"
        msg.mime = "media"
        msg.meta = True
    elif "(file attached)" in message:
        process_attached_file(msg, message.split("(file attached)")[0].strip(), file_path)
    else:
        message = message.removesuffix("\r\n").removesuffix("\n")
        msg.data = message.replace("\r\n", "<br>").replace("\n", "<br>")


def process_ios_attachment(msg, caption, file_name, file_path):
    """Process an iOS attachment, where the caption comes before the marker"""
    caption = caption.replace("\u200e", "").strip()
    process_attached_file(msg, file_name, file_path)
    if caption:
        msg.caption = caption


def process_attached_file(msg, file_name, file_path):
    """Process an attached file in a message"""
    mime = MimeTypes()
    msg.media = True

    # Check if the file exists
    attached_file_path = os.path.join(os.path.dirname(file_path), file_name)

    if os.path.isfile(attached_file_path):
        msg.data = attached_file_path
        guess = mime.guess_type(attached_file_path)[0]
        msg.mime = guess if guess is not None else "application/octet-stream"
    else:
        msg.data = "The media is missing"
        msg.mime = "media"
        msg.meta = True


def process_message_continuation(line, index, chat, file_path):
    """Process a line that continues a previous message"""
    text = line.strip()

    # Find the previous message
    lookback = index - 1
    while lookback not in chat.keys():
        lookback -= 1
        if lookback < 0:
            # Nothing to continue: a blank line before the first message, or a
            # file in another layout (e.g. an iPhone export)
            if not text:
                return
            raise ValueError(
                f"Line {index + 1} is not in the expected exported chat format: {text!r}"
            )

    msg = chat.get_message(lookback)

    # Add the continuation line to the message
    caption_tail, attached_file = _parse_ios_attachment(text)
    if attached_file is not None and not msg.media and not msg.meta:
        # The message so far is the start of a multi-line caption
        full_caption = msg.data.replace("<br>", "\n") + "\n" + caption_tail
        process_ios_attachment(msg, full_caption, attached_file, file_path)
    elif msg.media:
        msg.caption = text if msg.caption is None else f"{msg.caption}\n{text}"
    else:
        msg.data += "<br>" + text


def resolve_senders(chat, you):
    """
    Show who sent each message if the chat is a group chat

    With more than two senders, "you" cannot be inferred from who is not the
    contact, so ask unless the first sender is already known to be the user.
    """
    messages = list(chat.values())
    senders = list(dict.fromkeys(msg.sender for msg in messages if msg.sender is not None))
    is_group = len(senders) > 2

    if not is_group:
        for msg in messages:
            msg.sender = None
        return

    chat.name = None  # It is the name of one of the members
    if you != senders[0]:
        you = prompt_for_group_member(senders[1:])

    for msg in messages:
        if msg.sender is None:
            continue
        msg.from_me = msg.sender == you
        if msg.from_me:
            msg.sender = None


def prompt_for_group_member(senders):
    """Ask the user which of the senders in a group chat they are"""
    sender_list = "\n".join(f"{number}. {name}" for number, name in enumerate(senders, 1))
    logging.info("This is a group chat. Which sender are you?\n%s", sender_list)
    while True:
        ans = input(f"Enter a number from 1 to {len(senders)}, or 0 if you are not listed: ").strip()
        if ans.isdecimal() and int(ans) <= len(senders):
            return senders[int(ans) - 1] if int(ans) > 0 else None


def prompt_for_user_identification(name):
    """Ask the user if the given name is their username"""
    while True:
        ans = input(f"\r\x1b[KIs '{name}' you? (Y/N)").lower()
        if ans == "y":
            return name
        elif ans == "n":
            return ""
