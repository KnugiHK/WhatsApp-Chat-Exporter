#!/usr/bin/python3

import logging
import re
import sqlite3
import os
import shutil
import multiprocessing
import stat
from tqdm import tqdm
from pathlib import Path
from mimetypes import MimeTypes
from markupsafe import Markup, escape
from contextlib import closing
from base64 import b64decode, b64encode
from collections import defaultdict
from functools import lru_cache
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import MAX_SIZE, MEDIA_WITH_CAPTION, ROW_SIZE, JidType, Device, get_jid_map_sql
from Whatsapp_Chat_Exporter.utility import rendering, get_file_name, setup_template, get_cond_for_empty
from Whatsapp_Chat_Exporter.utility import (
    get_status_location,
    get_tailwind_location,
    convert_time_unit,
    OptionalSQL,
    _to_html_media_path,
    log_missing_media
)
from Whatsapp_Chat_Exporter.utility import warn_about_large_html_files, _date_from_timestamp, sanitize_path_join
from Whatsapp_Chat_Exporter.utility import get_chat_condition, safe_name, bytes_to_readable, determine_metadata
from Whatsapp_Chat_Exporter.media_timestamp import process_media_with_timestamp


# message_association.association_type of an HD copy (7 = video, 12 = photo)
HD_ASSOCIATION_TYPES = (7, 12)

_MENTION_RE = re.compile(r"@(\d+)\b(?![.-]\w)", re.ASCII)


def contacts(db, data, enrich_from_vcards):
    """
    Process WhatsApp contacts from the database.

    Args:
        db: Database connection
        data: Data store object
        enrich_from_vcards: Path to vCard file for contact enrichment

    Returns:
        bool: False if no contacts found, True otherwise
    """
    c = db.cursor()
    c.execute("SELECT count() FROM wa_contacts")
    total_row_number = c.fetchone()[0]

    if total_row_number == 0:
        if enrich_from_vcards is not None:
            logging.info(
                "No contacts profiles found in the default database, contacts will be imported from the specified vCard file.")
        else:
            logging.warning(
                "No contacts profiles found in the default database, consider using --enrich-from-vcards for adopting names from exported contacts from Google")
        return False

    c.execute(
        "SELECT jid, COALESCE(display_name, wa_name) as display_name, status FROM wa_contacts;")

    with tqdm(total=total_row_number, desc="Processing contacts", unit="contact", leave=False) as pbar:
        while (row := _fetch_row_safely(c)) is not None:
            # The database can hold multiple rows per JID; merge missing fields like iOS.
            current_chat = data.get_chat(row["jid"])
            if current_chat is None:
                current_chat = data.add_chat(row["jid"], ChatStore(Device.ANDROID))
            current_chat.name = current_chat.name or row["display_name"]
            current_chat.status = current_chat.status or row["status"]
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} contacts in {convert_time_unit(total_time)}")

    return True


def messages(db, data, media_folder, timezone_offset, filter_date, filter_chat, filter_empty):
    """
    Process WhatsApp messages from the database.

    Args:
        db: Database connection
        data: Data store object
        media_folder: Folder containing media files
        timezone_offset: Timezone offset
        filter_date: Date filter condition
        filter_chat: Chat filter conditions
        filter_empty: Filter for empty chats
    """
    c = db.cursor()
    total_row_number = _get_message_count(
        c, filter_empty, filter_date, filter_chat, data.get_system("jid_map_exists"))

    try:
        content_cursor = _get_messages_cursor_legacy(
            c, filter_empty, filter_date, filter_chat)
        table_message = False
    except sqlite3.OperationalError as e:
        logging.debug(
            f'Got sql error "{e}" in _get_message_cursor_legacy trying fallback.\n')
        try:
            content_cursor = _get_messages_cursor_new(
                c,
                filter_empty,
                filter_date,
                filter_chat,
                data.get_system("transcription_selection"),
                data.get_system("jid_map_exists"),
                data.get_system("media_caption_selection"),
                data.get_system("call_log_sql"),
            )
            table_message = True
        except Exception as e:
            raise e

    message_mentions_sql = data.get_system("message_mentions_sql")
    message_mentions_map = (
        _get_message_mentions(db, "message_mentions", message_mentions_sql)
        if table_message
        else {}
    )
    message_quoted_mentions_map = (
        _get_message_mentions(db, "message_quoted_mentions", message_mentions_sql)
        if table_message
        else {}
    )

    lid_map = data.get_system("lid_map")
    with tqdm(total=total_row_number, desc="Processing messages", unit="msg", leave=False) as pbar:
        while batch := _fetch_batch_safely(content_cursor):
            for content in batch:
                _process_single_message(
                    data,
                    content,
                    table_message,
                    timezone_offset,
                    lid_map=lid_map,
                    mentions_map=message_mentions_map,
                    quoted_mentions_map=message_quoted_mentions_map
                )
            pbar.update(len(batch))
        total_time = pbar.format_dict['elapsed']
    _get_reactions(db, data)
    logging.info(
        f"Processed {total_row_number} messages in {convert_time_unit(total_time)}")

# Helper functions for message processing


def _get_message_count(cursor, filter_empty, filter_date, filter_chat, jid_map_exists):
    """Get the total number of messages to process."""
    try:
        empty_filter = get_cond_for_empty(
            filter_empty, "messages.key_remote_jid", "messages.needs_push")
        date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''
        include_filter = get_chat_condition(
            filter_chat[0], True, ["messages.key_remote_jid", "messages.remote_resource"], "jid", "android")
        exclude_filter = get_chat_condition(
            filter_chat[1], False, ["messages.key_remote_jid", "messages.remote_resource"], "jid", "android")

        cursor.execute(f"""SELECT count()
                      FROM messages
                        INNER JOIN jid
                            ON messages.key_remote_jid = jid.raw_string
                        LEFT JOIN chat
                            ON chat.jid_row_id = jid._id
                      WHERE 1=1
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}""")
    except sqlite3.OperationalError as e:
        logging.debug(
            f'Got sql error "{e}" in _get_message_count trying fallback.\n')

        empty_filter = get_cond_for_empty(
            filter_empty, "key_remote_jid", "broadcast")
        date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''
        remote_jid_sql, group_jid_sql = get_jid_map_sql(jid_map_exists)
        include_filter = get_chat_condition(
            filter_chat[0], True, ["key_remote_jid", "group_sender_jid"], "jid", "android")
        exclude_filter = get_chat_condition(
            filter_chat[1], False, ["key_remote_jid", "group_sender_jid"], "jid", "android")

        cursor.execute(f"""SELECT count(),
                        {remote_jid_sql.selection} as key_remote_jid,
                        {group_jid_sql.selection} as group_sender_jid
                      FROM message
                        LEFT JOIN chat
                            ON chat._id = message.chat_row_id
                        INNER JOIN jid
                            ON jid._id = chat.jid_row_id
                        INNER JOIN jid jid_global
                            ON jid_global._id = chat.jid_row_id
                        LEFT JOIN jid jid_group
                            ON jid_group._id = message.sender_jid_row_id
                        {remote_jid_sql.join}
                      WHERE 1=1
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}""")
    return cursor.fetchone()[0]


def _get_messages_cursor_legacy(cursor, filter_empty, filter_date, filter_chat):
    """Get cursor for legacy database schema."""
    empty_filter = get_cond_for_empty(
        filter_empty, "messages.key_remote_jid", "messages.needs_push")
    date_filter = f'AND messages.timestamp {filter_date}' if filter_date is not None else ''
    include_filter = get_chat_condition(
        filter_chat[0], True, ["messages.key_remote_jid", "messages.remote_resource"], "jid_global", "android")
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["messages.key_remote_jid", "messages.remote_resource"], "jid_global", "android")

    cursor.execute(f"""SELECT messages.key_remote_jid,
                            messages._id,
                            messages.key_from_me,
                            messages.timestamp,
                            messages.data,
                            messages.status,
                            messages.edit_version,
                            messages.thumb_image,
                            messages.remote_resource,
                            CAST(messages.media_wa_type as INTEGER) as media_wa_type,
                            messages.latitude,
                            messages.longitude,
                            messages_quotes.key_id as quoted,
                            messages.key_id,
                            messages_quotes.data as quoted_data,
                            messages.media_caption,
                            messages.mentioned_jids,
                            missed_call_logs.video_call,
                            chat.subject as chat_subject,
                            message_system.action_type,
                            message_system_group.is_me_joined,
                            jid_old.raw_string as old_jid,
                            jid_new.raw_string as new_jid,
                            jid_global.type as jid_type,
                            CASE
                                WHEN receipt_user.receipt_timestamp > 0 THEN receipt_user.receipt_timestamp
                                WHEN messages.received_timestamp > 0 THEN messages.received_timestamp
                                ELSE NULL
                            END AS received_timestamp,
                            CASE
                                WHEN receipt_user.read_timestamp > 0 THEN receipt_user.read_timestamp
                                WHEN receipt_user.played_timestamp > 0 THEN receipt_user.played_timestamp
                                WHEN messages.read_device_timestamp > 0 THEN messages.read_device_timestamp
                                ELSE NULL
                            END AS read_timestamp
                    FROM messages
                        LEFT JOIN messages_quotes
                            ON messages.quoted_row_id = messages_quotes._id
                        LEFT JOIN missed_call_logs
                            ON messages._id = missed_call_logs.message_row_id
                        INNER JOIN jid jid_global
                            ON messages.key_remote_jid = jid_global.raw_string
                        LEFT JOIN chat
                            ON chat.jid_row_id = jid_global._id
                        LEFT JOIN message_system
                            ON message_system.message_row_id = messages._id
                        LEFT JOIN message_system_group
                            ON message_system_group.message_row_id = messages._id
                        LEFT JOIN message_system_number_change
                            ON message_system_number_change.message_row_id = messages._id
                        LEFT JOIN jid jid_old
                            ON jid_old._id = message_system_number_change.old_jid_row_id
                        LEFT JOIN jid jid_new
                            ON jid_new._id = message_system_number_change.new_jid_row_id
                        LEFT JOIN receipt_user
                            ON receipt_user.message_row_id = messages._id
                    WHERE messages.key_remote_jid <> '-1'
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}
                    GROUP BY messages._id
                    ORDER BY messages.timestamp ASC;""")
    return cursor


def _get_messages_cursor_new(
    cursor,
    filter_empty,
    filter_date,
    filter_chat,
    transcription_sql: OptionalSQL,
    jid_map_exists,
    media_caption_sql: OptionalSQL,
    call_log_sql: OptionalSQL
):
    """Get cursor for new database schema."""
    empty_filter = get_cond_for_empty(
        filter_empty, "key_remote_jid", "broadcast")
    date_filter = f'AND message.timestamp {filter_date}' if filter_date is not None else ''
    remote_jid_sql, group_jid_sql = get_jid_map_sql(jid_map_exists)
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid", "group_sender_jid"], "jid_global", "android")
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid", "group_sender_jid"], "jid_global", "android")

    cursor.execute(f"""SELECT {remote_jid_sql.selection} as key_remote_jid,
                            message._id,
                            message.from_me as key_from_me,
                            message.timestamp,
                            message.text_data as data,
                            message.status,
                            message_future.version as edit_version,
                            message_thumbnail.thumbnail as thumb_image,
                            message_media.file_path as remote_resource,
                            message_location.latitude,
                            message_location.longitude,
                            message_quoted.key_id as quoted,
                            message.key_id,
                            message_quoted.text_data as quoted_data,
                            message.message_type as media_wa_type,
                            {group_jid_sql.selection} as group_sender_jid,
                            chat.subject as chat_subject,
                            missed_call_logs.video_call,
                            {call_log_sql.selection}
                            message.sender_jid_row_id,
                            message_system.action_type,
                            message_system_group.is_me_joined,
                            jid_old.raw_string as old_jid,
                            jid_new.raw_string as new_jid,
                            jid_global.type as jid_type,
                            CASE 
                                WHEN receipt_user.receipt_timestamp > 0 THEN receipt_user.receipt_timestamp
                                WHEN message.received_timestamp > 0 THEN message.received_timestamp
                                ELSE message.timestamp
                            END AS received_timestamp,
                            CASE 
                                WHEN receipt_user.read_timestamp > 0 THEN receipt_user.read_timestamp
                                WHEN receipt_user.played_timestamp > 0 THEN receipt_user.played_timestamp
                                ELSE receipt_user.played_timestamp
                            END AS read_timestamp,
                            {transcription_sql.selection},
                            {media_caption_sql.selection}
                    FROM message
                        LEFT JOIN message_quoted
                            ON message_quoted.message_row_id = message._id
                        LEFT JOIN message_location
                            ON message_location.message_row_id = message._id
                        LEFT JOIN message_media
                            ON message_media.message_row_id = message._id
                        LEFT JOIN message_thumbnail
                            ON message_thumbnail.message_row_id = message._id
                        LEFT JOIN message_future
                            ON message_future.message_row_id = message._id
                        LEFT JOIN chat
                            ON chat._id = message.chat_row_id
                        INNER JOIN jid jid_global
                            ON jid_global._id = chat.jid_row_id
                        LEFT JOIN jid jid_group
                            ON jid_group._id = message.sender_jid_row_id
                        LEFT JOIN missed_call_logs
                            ON message._id = missed_call_logs.message_row_id
                        LEFT JOIN message_system
                            ON message_system.message_row_id = message._id
                        LEFT JOIN message_system_group
                            ON message_system_group.message_row_id = message._id
                        LEFT JOIN message_system_number_change
                            ON message_system_number_change.message_row_id = message._id
                        LEFT JOIN jid jid_old
                            ON jid_old._id = message_system_number_change.old_jid_row_id
                        LEFT JOIN jid jid_new
                            ON jid_new._id = message_system_number_change.new_jid_row_id
                        LEFT JOIN receipt_user
                            ON receipt_user.message_row_id = message._id
                        {call_log_sql.join}
                        {remote_jid_sql.join}
                    WHERE key_remote_jid <> '-1'
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}
                    GROUP BY message._id;""")
    return cursor


def _fetch_row_safely(cursor, max_consecutive_errors=100):
    """Safely fetch a row from cursor, handling operational errors."""
    consecutive_errors = 0
    while True:
        try:
            return cursor.fetchone()
        except sqlite3.OperationalError as e:
            # Not sure how often this might happen, but this check should reduce the overhead
            # if DEBUG flag is not set.
            consecutive_errors += 1
            if logging.isEnabledFor(logging.DEBUG):
                logging.debug(
                    f'Got sql error "{e}" in _fetch_row_safely ignoring row.\n')
            if consecutive_errors >= max_consecutive_errors:
                logging.error(
                    f"Aborting cursor iteration after {consecutive_errors} consecutive SQL errors: {e}"
                )
                raise


def _fetch_batch_safely(cursor, batch_size=4096, max_consecutive_errors=100):
    """Fetch a batch of rows from cursor, falling back to row-by-row on SQL errors."""
    try:
        return cursor.fetchmany(batch_size)
    except sqlite3.OperationalError as e:
        if logging.isEnabledFor(logging.DEBUG):
            logging.debug(
                f'Got sql error "{e}" in _fetch_batch_safely falling back to single row.\n')
        row = _fetch_row_safely(cursor, max_consecutive_errors=max_consecutive_errors)
        return [row] if row is not None else []


def _process_single_message(
    data,
    content,
    table_message,
    timezone_offset,
    *,
    lid_map=None,
    mentions_map=None,
    quoted_mentions_map=None,
):
    """Process a single message row."""
    if table_message and any(m is None for m in (mentions_map, quoted_mentions_map, lid_map)):
        raise ValueError(
            "lid_map, mentions_map, quoted_mentions_map "
            "must not be None when table_message is True"
        )
    
    if content["key_remote_jid"] is None:
        return

    # Get or create the chat
    current_chat = data.get_chat(content["key_remote_jid"])
    if current_chat is None:
        current_chat = data.add_chat(content["key_remote_jid"], ChatStore(
            Device.ANDROID, content["chat_subject"]))
    # Determine sender_jid_row_id
    if "sender_jid_row_id" in content:
        sender_jid_row_id = content["sender_jid_row_id"]
    else:
        sender_jid_row_id = None

    # Create message object
    message = Message(
        from_me=not sender_jid_row_id and content["key_from_me"],
        timestamp=content["timestamp"],
        time=content["timestamp"],
        key_id=content["key_id"],
        timezone_offset=timezone_offset,
        message_type=content["media_wa_type"],
        received_timestamp=content["received_timestamp"],
        read_timestamp=content["read_timestamp"]
    )

    # Handle binary data
    if isinstance(content["data"], bytes):
        _process_binary_message(message, content)
        current_chat.add_message(content["_id"], message)
        return

    # Set sender for group chats
    if content["jid_type"] == JidType.GROUP and content["key_from_me"] == 0:
        _set_group_sender(message, content, data, table_message)
    else:
        message.sender = None

    # Handle quoted messages
    if content["quoted"] is not None:
        message.reply = content["quoted"]
        q = content["quoted_data"]
        message.quoted_data = q[:201] + "..." if q and len(q) > 200 else q

    else:
        message.reply = None

    # Handle message caption
    if not table_message and content["media_caption"] is not None:
        # Old schema
        message.caption = content["media_caption"]
    elif table_message:
        # New schema
        if content["media_caption"] and content["media_wa_type"] != 15:
            # A deleted message (15) shows no caption.
            message.caption = content["media_caption"]
        elif content["media_wa_type"] in MEDIA_WITH_CAPTION and content["data"] is not None:
            message.caption = content["data"]
        elif content["media_wa_type"] == 2 and content["transcription_text"] is not None:
            message.caption = f'"{content["transcription_text"]}"'
    else:
        message.caption = None

    # Handle message content based on status
    if content["status"] == 6:  # 6 = Metadata
        _process_metadata_message(message, content, data, table_message)
    else:
        # Real message
        _process_regular_message(message, content, table_message)

    if table_message:
        msg_mentions = mentions_map.get(content["_id"])
        quoted_mentions = quoted_mentions_map.get(content["_id"])
    else:
        msg_mentions = _parse_mentioned_jids(content["mentioned_jids"])
        quoted_mentions = None

    if message.data and "@" in message.data:
        message.data = _resolve_mentions(message.data, data, lid_map, msg_mentions)
    if message.caption and "@" in message.caption:
        message.caption = _resolve_mentions(message.caption, data, lid_map, msg_mentions)
    if message.quoted_data and "@" in message.quoted_data:
        message.quoted_data = _resolve_mentions(message.quoted_data, data, lid_map, quoted_mentions)

    current_chat.add_message(content["_id"], message)


def _process_binary_message(message, content):
    """Process binary message data."""
    encoded_input = b64encode(b64encode(content["data"])).decode()
    link_text = b64encode(content["data"]).decode("utf-8")
    message.data = (
        Markup("The message is binary data and its base64 is "
               '<a href="https://gchq.github.io/CyberChef/#recipe=From_Base64'
               "('A-Za-z0-9%2B/%3D',true,false)Text_Encoding_Brute_Force"
               "('Decode')&input=")
        + Markup(encoded_input)
        + Markup('">') + Markup(link_text) + Markup("</a>")
    )
    message.meta = True


def _set_group_sender(message, content, data, table_message):
    """Set sender name for group messages."""
    name = fallback = None
    if table_message:
        if content["sender_jid_row_id"] > 0:
            _jid = content["group_sender_jid"]
            if _jid in data:
                name = data.get_chat(_jid).name
            if "@" in _jid:
                fallback = _jid.split('@')[0]
    else:
        if content["remote_resource"] is not None:
            if content["remote_resource"] in data:
                name = data.get_chat(content["remote_resource"]).name
            if "@" in content["remote_resource"]:
                fallback = content["remote_resource"].split('@')[0]

    message.sender = name or fallback


def _process_metadata_message(message, content, data, table_message):
    """Process metadata message."""
    message.meta = True
    name = fallback = None

    if table_message:
        if content["sender_jid_row_id"] > 0:
            _jid = content["group_sender_jid"]
            if _jid in data:
                name = data.get_chat(_jid).name
            if "@" in _jid:
                fallback = _jid.split('@')[0]
        else:
            name = "You"
    else:
        _jid = content["remote_resource"]
        if _jid is not None:
            if _jid in data:
                name = data.get_chat(_jid).name
            if "@" in _jid:
                fallback = _jid.split('@')[0]
        else:
            name = "You"

    message.data = determine_metadata(content, name or fallback)

    if message.data is None:
        if table_message and content["call_result"] is not None:
            # Call entry in the chat
            message.meta = True
            call_type = "video" if content["call_video_call"] else "voice"
            outcome = _call_outcome(
                content["call_result"], message.from_me,
                content["call_duration"], content["call_bytes_transferred"])
            message.data = f"A {call_type} call was {outcome}"
        elif content["video_call"] is not None:  # Missed call in other ocasions
            message.meta = True
            if content["video_call"] == 1:
                message.data = "A video call was missed"
            elif content["video_call"] == 0:
                message.data = "A voice call was missed"
        elif content["data"] is None and content["thumb_image"] is None:
            message.meta = True
            message.data = None


def _process_regular_message(message, content, table_message):
    """Process regular (non-metadata) message."""
    message.sticker = content["media_wa_type"] == 20  # Sticker is a message

    if content["key_from_me"] == 1:
        if content["status"] == 5 and content["edit_version"] == 7 or table_message and content["media_wa_type"] == 15:
            msg = "Message deleted"
            message.meta = True
        else:
            if content["media_wa_type"] == 5:
                msg = f"Location shared: {content['latitude'], content['longitude']}"
                message.meta = True
            else:
                msg = content["data"]
                if msg is not None:
                    msg = _format_message_text(msg)
    else:
        if content["status"] == 0 and content["edit_version"] == 7 or table_message and content["media_wa_type"] == 15:
            msg = "Message deleted"
            message.meta = True
        else:
            if content["media_wa_type"] == 5:
                msg = f"Location shared: {content['latitude'], content['longitude']}"
                message.meta = True
            else:
                msg = content["data"]
                if msg is not None:
                    msg = _format_message_text(msg)

    message.data = msg


def _format_message_text(text):
    """Format message text, replacing newlines with HTML breaks."""
    if "\r\n" in text:
        text = text.replace("\r\n", " <br>")
    if "\n" in text:
        text = text.replace("\n", " <br>")
    return text


def _parse_mentioned_jids(value):
    """Parse legacy messages.mentioned_jids into an ordered list of JID strings."""
    if not isinstance(value, str) or not value.strip():
        return []
    return [jid for part in value.split(",") if (jid := part.strip())]


def _get_message_mentions(db, table_name, pn_jid_sql: OptionalSQL):
    """Preload mention metadata keyed by message_row_id for modern schemas."""
    query = f"""
        SELECT {table_name}.message_row_id AS message_row_id,
               j.raw_string AS jid_raw,
               j.user AS jid_user,
               {pn_jid_sql.selection},
               {table_name}.display_name AS display_name
        FROM {table_name}
            INNER JOIN jid j
                ON j._id = {table_name}.jid_row_id
            {pn_jid_sql.join}
        WHERE {table_name}.jid_row_id IS NOT NULL AND {table_name}.jid_row_id > 0
        ORDER BY {table_name}._id ASC
    """
    try:
        with closing(db.cursor()) as c:
            c.execute(query)
            mentions_map: dict[object, list[dict[str, object]]] = defaultdict(list)
            for msg_id, jid_raw, jid_user, pn_jid, display_name in c:
                mentions_map[msg_id].append({
                    "jid_raw": jid_raw,
                    "jid_user": jid_user,
                    "pn_jid": pn_jid,
                    "display_name": display_name,
                })
            return mentions_map
    except sqlite3.OperationalError as e:
        logging.warning(
            f'Could not obtain {table_name} table; returning empty mentions map.'
        )
        logging.debug(
            f'Failed query in _get_message_mentions for {table_name} ({e}):\n{query}',
            exc_info=True,
        )
        return {}


def _mention_label(jid, data, lid_map, pn_jid=None):
    """Resolve a mentioned JID to its contact-book name, falling back to its phone number."""
    if not jid and not pn_jid:
        return None

    resolved_jid = pn_jid
    if resolved_jid is None and isinstance(jid, str):
        user, _, server = jid.partition("@")
        if server == "lid" and user in lid_map and lid_map[user] is not None:
            resolved_jid = lid_map[user]

    for candidate in (resolved_jid, jid):
        if candidate and candidate in data:
            name = data.get_chat(candidate).name
            if name:
                return name

    target = resolved_jid or jid
    if isinstance(target, str) and "@" in target:
        return target.split("@", 1)[0]
    return None


def _resolve_digits(digits, data, lid_map):
    pn_jid = lid_map.get(digits)
    if pn_jid is not None:
        name = data.get_chat(pn_jid).name if pn_jid in data else None
        return "@" + (name or pn_jid.split("@")[0])
    candidate = f"{digits}@s.whatsapp.net"
    if candidate in data:
        name = data.get_chat(candidate).name
        if name:
            return "@" + name
    return "@" + digits


def _normalize_mention_entry(mention):
    """Normalize a raw mention entry into (jid_raw, jid_user, pn_jid, display_name)."""
    if isinstance(mention, str):
        jid_raw = mention.strip()
        jid_user = jid_raw.split("@", 1)[0] if "@" in jid_raw else jid_raw
        return jid_raw, jid_user, None, None

    if isinstance(mention, dict):
        jid_raw = mention.get("jid_raw")
        jid_user = mention.get("jid_user")
        pn_jid = mention.get("pn_jid")
        display_name = mention.get("display_name")
        if not jid_user and isinstance(jid_raw, str) and "@" in jid_raw:
            jid_user = jid_raw.split("@", 1)[0]
        return jid_raw, jid_user, pn_jid, display_name

    logging.debug(
        "Skipping unexpected mention entry of type %s: %r",
        type(mention).__name__,
        mention,
    )
    return None


def _build_mention_alias_map(mentions, data, lid_map):
    """Map known mention aliases (display names, JID users, phone users, labels) to labels."""
    alias_to_label = {}
    for mention in mentions or ():
        normalized = _normalize_mention_entry(mention)
        if normalized is None:
            continue

        jid_raw, jid_user, pn_jid, display_name = normalized
        label = _mention_label(jid_raw, data, lid_map, pn_jid=pn_jid)
        if not label:
            continue

        resolved_pn = pn_jid if pn_jid is not None else lid_map.get(jid_user)
        pn_user = (
            resolved_pn.split("@", 1)[0]
            if isinstance(resolved_pn, str) and "@" in resolved_pn
            else None
        )
        for alias in (display_name, jid_user, pn_user, label):
            if alias and isinstance(alias, str):
                alias_to_label.setdefault(alias, label)

    return alias_to_label


@lru_cache(maxsize=256)
def _compile_mention_pattern(sorted_aliases: tuple[str, ...]) -> re.Pattern[str]:
    alias_group = "|".join(re.escape(a) for a in sorted_aliases)
    return re.compile(
        rf"@((?:{alias_group})(?!\w)|\d+\b)(?![.-]\w)"
    )


def _resolve_mentions(text, data, lid_map, mentions=None):
    """Replace @<alias>, @<LID>, or @<phone-number> mentions using metadata 
       and contact-book names. Falling back to regex/phone matching.

    Args:
        text: Message text to resolve, or ``None`` if no text is present.
        data: Chat collection containing chats/contacts (and system fallbacks if used).
        lid_map: Mapping from LID identifiers to phone-number JIDs. Must be a
            populated or empty ``dict`` (never ``None``).
        mentions: Optional list of mention metadata entries for the message.

    Returns:
        The text with resolvable mentions replaced, or ``None`` when ``text`` is ``None``.
    """
    if not isinstance(lid_map, dict):
        raise TypeError("lid_map must be a dict (empty or populated)")
    if not isinstance(text, str) or "@" not in text:
        return text

    if not mentions:
        return _MENTION_RE.sub(
            lambda m: _resolve_digits(m.group(1), data, lid_map),
            text,
        )

    alias_to_label = _build_mention_alias_map(mentions, data, lid_map)
    if not alias_to_label:
        return _MENTION_RE.sub(
            lambda m: _resolve_digits(m.group(1), data, lid_map),
            text,
        )

    sorted_aliases = tuple(sorted(alias_to_label, key=len, reverse=True))
    pattern = _compile_mention_pattern(sorted_aliases)

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        label = alias_to_label.get(token)
        if label is not None:
            return "@" + label
        return _resolve_digits(token, data, lid_map)

    return pattern.sub(_replace, text)


def _get_reactions(db, data):
    """
    Process message reactions. Only new schema is supported.
    Chat filter is not applied here at the moment. Maybe in the future.
    """
    c = db.cursor()

    try:
        # Check if tables exist, old schema might not have reactions or in somewhere else
        c.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='message_add_on'")
        if c.fetchone()[0] == 0:
            return

        logging.info("Processing reactions...", extra={"clear": True})

        # Resolve LIDs to phone number JIDs the same way messages are keyed,
        # so reactors match message senders and reactions in LID-keyed chats are not dropped.
        reaction_sql = data.get_system("reaction_sql")
        c.execute(f"""
            SELECT
                message_add_on.parent_message_row_id,
                message_add_on_reaction.reaction,
                message_add_on.from_me,
                {reaction_sql.selection},
                message_add_on_reaction.sender_timestamp
            FROM message_add_on
                INNER JOIN message_add_on_reaction 
                    ON message_add_on._id = message_add_on_reaction.message_add_on_row_id
                LEFT JOIN jid 
                    ON message_add_on.sender_jid_row_id = jid._id
                LEFT JOIN chat 
                    ON message_add_on.chat_row_id = chat._id
                LEFT JOIN jid chat_jid 
                    ON chat.jid_row_id = chat_jid._id
                {reaction_sql.join}
        """)
    except sqlite3.OperationalError:
        logging.warning(
            f"Could not fetch reactions (schema might be too old or incompatible)")
        return

    rows = c.fetchall()
    total_row_number = len(rows)

    with tqdm(total=total_row_number, desc="Processing reactions", unit="reaction", leave=False) as pbar:
        for row in rows:
            parent_id = row["parent_message_row_id"]
            reaction = row["reaction"]
            chat_id = row["chat_jid_raw"]
            _react_timestamp = row["sender_timestamp"]

            if chat_id and chat_id in data:
                chat = data[chat_id]
                if parent_id in chat._messages:
                    message = chat._messages[parent_id]

                    # Determine sender name
                    sender_name = None
                    if row["from_me"]:
                        sender_name = "You"
                    elif row["sender_jid_raw"]:
                        sender_jid = row["sender_jid_raw"]
                        if sender_jid in data:
                            sender_name = data[sender_jid].name
                        if not sender_name:
                            sender_name = sender_jid.split(
                                '@')[0] if "@" in sender_jid else sender_jid

                    if not sender_name:
                        sender_name = "Unknown"

                    message.reactions[sender_name] = reaction
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} reactions in {convert_time_unit(total_time)}")


def media(db, data, media_folder, filter_date, filter_chat, filter_empty, separate_media=True, fix_dot_files=False,
          embed_exif=False, rename_media=False, timing=None):
    """
    Process WhatsApp media files from the database.

    Args:
        db: Database connection
        data: Data store object
        media_folder: Folder containing media files
        filter_date: Date filter condition
        filter_chat: Chat filter conditions
        filter_empty: Filter for empty chats
        separate_media: Whether to separate media files by chat
        fix_dot_files: Whether to fix media files with leading dot in the name
        embed_exif: Whether to embed EXIF timestamp in media files
        rename_media: Whether to rename media files with timestamp prefix
        timing: Timing info for timestamp formatting
    """
    c = db.cursor()
    total_row_number = _get_media_count(
        c, filter_empty, filter_date, filter_chat)
    try:
        content_cursor = _get_media_cursor_legacy(
            c, filter_empty, filter_date, filter_chat)
    except sqlite3.OperationalError as e:
        logging.debug(
            f'Got sql error "{e}" in _get_media_cursor_legacy trying fallback.\n')
        content_cursor = _get_media_cursor_new(
            c, filter_empty, filter_date, filter_chat)

    mime = MimeTypes()

    # Ensure thumbnails directory exists
    Path(f"{media_folder}/thumbnails").mkdir(parents=True, exist_ok=True)

    norm_base = f"{media_folder.replace(os.sep, '/').rstrip('/')}/"
    html_media_base = f"file:///{norm_base.lstrip('/')}" if os.path.isabs(norm_base) else norm_base
    for chat in data._chats.values():
        if chat.media_base == "":
            chat.media_base = html_media_base

    resolved_media_folder = os.path.realpath(media_folder)

    missing = 0
    looked_up = 0
    created_dirs = set()
    with tqdm(total=total_row_number, desc="Processing media", unit="media", leave=False) as pbar:
        while (content := _fetch_row_safely(content_cursor)) is not None:
            found = _process_single_media(
                data, content, resolved_media_folder, mime, separate_media, created_dirs,
                fix_dot_files, embed_exif, rename_media, timing)
            if found is not None:
                looked_up += 1
                missing += not found
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} media in {convert_time_unit(total_time)}")
    log_missing_media(missing, looked_up, media_folder)


def merge_hd_media(db, data):
    """
    Show media sent in HD once, as WhatsApp does. WhatsApp stores the HD copy as a
    second message (child) linked to the standard one (parent).
    """
    c = db.cursor()
    try:
        c.execute(f"""SELECT child_message_row_id, parent_message_row_id
                      FROM message_association
                      WHERE association_type IN {HD_ASSOCIATION_TYPES}""")
        parents = {row[0]: row[1] for row in c.fetchall()}
    except sqlite3.OperationalError as e:
        # Databases of older WhatsApp versions do not have this table
        logging.debug(f'Got sql error "{e}" in merge_hd_media, HD media not merged.\n')
        return

    for chat in data._chats.values():
        merged_keys = {}
        for child_id in [i for i in chat.keys() if i in parents]:
            child = chat.get_message(child_id)
            parent = chat.get_message(parents[child_id])
            # Leave anything that is not a plain pair of media messages as it is
            if parent is None or not parent.media or not child.media or parent.hd:
                continue
            if child.mime != "media":  # The HD file exists
                parent.hd = True
                parent.sd_data = parent.data if parent.mime != "media" else None
                for key in ("data", "mime", "original_mime", "meta", "file_name", "file_size", "file_type"):
                    setattr(parent, key, getattr(child, key))
                parent.thumb = child.thumb or parent.thumb
            if parent.caption is None:
                parent.caption = child.caption
            parent.reactions = {**child.reactions, **parent.reactions}
            merged_keys[child.key_id] = parent.key_id
            chat.delete_message(child_id)

        if merged_keys:
            for message in chat.values():
                message.reply = merged_keys.get(message.reply, message.reply)


# Helper functions for media processing

def _get_media_count(cursor, filter_empty, filter_date, filter_chat):
    """Get the total number of media files to process."""
    try:
        empty_filter = get_cond_for_empty(
            filter_empty, "key_remote_jid", "messages.needs_push")
        date_filter = f'AND messages.timestamp {filter_date}' if filter_date is not None else ''
        include_filter = get_chat_condition(
            filter_chat[0], True, ["messages.key_remote_jid", "remote_resource"], "jid", "android")
        exclude_filter = get_chat_condition(
            filter_chat[1], False, ["messages.key_remote_jid", "remote_resource"], "jid", "android")

        cursor.execute(f"""SELECT count()
                    FROM message_media
                        INNER JOIN messages
                            ON message_media.message_row_id = messages._id
                        INNER JOIN jid
                            ON messages.key_remote_jid = jid.raw_string
                        LEFT JOIN chat
                            ON chat.jid_row_id = jid._id
                    WHERE 1=1  
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}""")
    except sqlite3.OperationalError as e:
        logging.debug(
            f'Got sql error "{e}" in _get_media_count trying fallback.\n')
        empty_filter = get_cond_for_empty(
            filter_empty, "jid.raw_string", "broadcast")
        date_filter = f'AND message.timestamp {filter_date}' if filter_date is not None else ''
        include_filter = get_chat_condition(
            filter_chat[0], True, ["key_remote_jid", "group_sender_jid"], "jid", "android")
        exclude_filter = get_chat_condition(
            filter_chat[1], False, ["key_remote_jid", "group_sender_jid"], "jid", "android")

        cursor.execute(f"""SELECT count(),
                        COALESCE(lid_global.raw_string, jid.raw_string) as key_remote_jid,
                        COALESCE(lid_group.raw_string, jid_group.raw_string) as group_sender_jid
                    FROM message_media
                        INNER JOIN message
                            ON message_media.message_row_id = message._id
                        LEFT JOIN chat
                            ON chat._id = message.chat_row_id
                        INNER JOIN jid
                            ON jid._id = chat.jid_row_id
                        LEFT JOIN jid jid_group
                            ON jid_group._id = message.sender_jid_row_id
                        LEFT JOIN jid_map as jid_map_global
                            ON chat.jid_row_id = jid_map_global.lid_row_id
                        LEFT JOIN jid lid_global
                            ON jid_map_global.jid_row_id = lid_global._id
                        LEFT JOIN jid_map as jid_map_group
                            ON message.sender_jid_row_id = jid_map_group.lid_row_id
                        LEFT JOIN jid lid_group
                            ON jid_map_group.jid_row_id = lid_group._id
                    WHERE 1=1    
                        {empty_filter}
                        {date_filter}
                        {include_filter}
                        {exclude_filter}""")
    return cursor.fetchone()[0]


def _get_media_cursor_legacy(cursor, filter_empty, filter_date, filter_chat):
    """Get cursor for legacy media database schema."""
    empty_filter = get_cond_for_empty(
        filter_empty, "messages.key_remote_jid", "messages.needs_push")
    date_filter = f'AND messages.timestamp {filter_date}' if filter_date is not None else ''
    include_filter = get_chat_condition(
        filter_chat[0], True, ["messages.key_remote_jid", "remote_resource"], "jid", "android")
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["messages.key_remote_jid", "remote_resource"], "jid", "android")

    cursor.execute(f"""SELECT messages.key_remote_jid,
                        message_row_id,
                        file_path,
                        message_url,
                        mime_type,
                        media_key,
                        file_hash,
                        thumbnail
                 FROM message_media
                    INNER JOIN messages
                        ON message_media.message_row_id = messages._id
                    LEFT JOIN media_hash_thumbnail
                        ON message_media.file_hash = media_hash_thumbnail.media_hash
                    INNER JOIN jid
                        ON messages.key_remote_jid = jid.raw_string
                    LEFT JOIN chat
                        ON chat.jid_row_id = jid._id
                WHERE jid.type <> 7
                    {empty_filter}
                    {date_filter}
                    {include_filter}
                    {exclude_filter}
                ORDER BY messages.key_remote_jid ASC""")
    return cursor


def _get_media_cursor_new(cursor, filter_empty, filter_date, filter_chat):
    """Get cursor for new media database schema."""
    empty_filter = get_cond_for_empty(
        filter_empty, "key_remote_jid", "broadcast")
    date_filter = f'AND message.timestamp {filter_date}' if filter_date is not None else ''
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid", "group_sender_jid"], "jid", "android")
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid", "group_sender_jid"], "jid", "android")

    cursor.execute(f"""SELECT COALESCE(lid_global.raw_string, jid.raw_string) as key_remote_jid,
                    message_row_id,
                    file_path,
                    message_url,
                    mime_type,
                    media_key,
                    file_hash,
                    thumbnail,
                    COALESCE(lid_group.raw_string, jid_group.raw_string) as group_sender_jid
                FROM message_media
                    INNER JOIN message
                        ON message_media.message_row_id = message._id
                    LEFT JOIN chat
                        ON chat._id = message.chat_row_id
                    INNER JOIN jid
                        ON jid._id = chat.jid_row_id
                    LEFT JOIN media_hash_thumbnail
                        ON message_media.file_hash = media_hash_thumbnail.media_hash
                    LEFT JOIN jid jid_group
                        ON jid_group._id = message.sender_jid_row_id
                    LEFT JOIN jid_map as jid_map_global
                        ON chat.jid_row_id = jid_map_global.lid_row_id
                    LEFT JOIN jid lid_global
                        ON jid_map_global.jid_row_id = lid_global._id
                    LEFT JOIN jid_map as jid_map_group
                        ON message.sender_jid_row_id = jid_map_group.lid_row_id
                    LEFT JOIN jid lid_group
                        ON jid_map_group.jid_row_id = lid_group._id
                WHERE jid.type <> 7
                    {empty_filter}
                    {date_filter}
                    {include_filter}
                    {exclude_filter}
                ORDER BY jid.raw_string ASC""")
    return cursor


def _try_stat_file(path: str) -> os.stat_result | None:
    """Return os.stat_result if path points to an existing regular file, else None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None



def _process_single_media(
        data, content, media_folder, mime, separate_media, created_dirs, 
        fix_dot_files=False, embed_exif=False, rename_media=False, timing=None,
    ):
    """
    Process a single media file. Returns whether its file exists, or None if the
    row was skipped or the media was never downloaded.
    """
    file_path = sanitize_path_join(media_folder, content['file_path'])
    current_chat = data.get_chat(content["key_remote_jid"])
    message = current_chat.get_message(content["message_row_id"]) if current_chat is not None else None
    if current_chat is None or message is None:
        logging.warning(
            f"Media ({content['file_path']}) skipped,\n"
            f"message {content['message_row_id']} in "
            f"chat {content['key_remote_jid']} not found")
        return None
    # Copy the text data to caption if it is missing. This is done for
    # messages that have no caption, are not meta messages, and have
    # text data in message.data (2 = Audio, 9 = Documents, whose text data is
    # the document title, 20 = Stickers).
    if (
        message.caption is None
        and not message.meta
        and message.data
        and message.message_type not in (2, 9, 20)
    ):
        message.caption = str(message.data).replace(" <br>", "\n")
        logging.warning(
            f"The caption hit the fallback for message {message.key_id} in chat {current_chat.name}. "
            f"Please report the message type ({message.message_type}) to the developers."
        )
    message.media = True
    # A document's text data is its title, the name WhatsApp shows for it: keep it as the
    # file's name before message.data becomes the file's path.
    title = None
    if message.message_type == 9 and not message.meta and message.data:
        title = str(message.data).replace(" <br>", " ").strip() or None

    # "media" below marks a missing file for rendering; keep the recorded type for JSON consumers
    message.original_mime = content["mime_type"]

    # Handle thumbnail
    if content["thumbnail"] is not None:
        thumb_path = f"{media_folder}/thumbnails/{b64decode(content['file_hash']).hex()}.png"
        if not os.path.isfile(thumb_path):
            with open(thumb_path, "wb") as f:
                f.write(content["thumbnail"])
        message.thumb = _to_html_media_path(thumb_path, media_folder)

    if file_path is not None and (st := _try_stat_file(file_path)) is not None:
        # Set mime type
        if content["mime_type"] is None:
            message.mime = mime.guess_type(file_path)[0] or "application/octet-stream"
        else:
            message.mime = content["mime_type"]

        if fix_dot_files and file_path.endswith("."):
            extension = mime.guess_extension(message.mime)
            if message.mime == "application/octet-stream" or not extension:
                new_file_path = file_path[:-1]
            else:
                new_file_path = file_path[:-1] + extension
            os.rename(file_path, new_file_path)
            file_path = new_file_path

        # Copy media to separate folder if needed
        if separate_media:
            chat_display_name = safe_name(current_chat.name or message.sender
                                          or content["key_remote_jid"].split('@')[0])
            current_filename = os.path.basename(file_path)
            new_folder = os.path.join(
                media_folder, "separated", chat_display_name)
            if new_folder not in created_dirs:
                Path(new_folder).mkdir(parents=True, exist_ok=True)
                created_dirs.add(new_folder)
            new_path = os.path.join(new_folder, current_filename)
            # Use timestamp processing if enabled
            if embed_exif or rename_media:
                final_path = process_media_with_timestamp(
                    file_path, new_path, message.timestamp,
                    timing, embed_exif, rename_media
                )
            else:
                final_path = new_path
                shutil.copy2(file_path, final_path)
        elif embed_exif or rename_media:
            # Handle in-place processing when not separating
            # Create a copy with timestamp processing in the same folder
            final_path = process_media_with_timestamp(
                file_path, file_path, message.timestamp,
                timing, embed_exif, rename_media
            )
        else:
            final_path = file_path
        message.data = _to_html_media_path(final_path, media_folder)
        _, filename = os.path.split(final_path)
        _, ext = os.path.splitext(filename)
        message.file_name = title or filename
        message.file_size = os.path.getsize(final_path) if embed_exif else st.st_size
        message.file_type = ext.lstrip(".").upper() or None
        return True
    else:
        message.file_name = title
        message.data = "The media has not been downloaded" if file_path is None else "The media is missing"
        message.mime = "media"
        message.meta = True
        return None if file_path is None else False


def vcard(db, data, media_folder, filter_date, filter_chat, filter_empty):
    """Process vCard data from WhatsApp database and save to files."""
    c = db.cursor()
    try:
        rows = _execute_vcard_query_modern(
            c, filter_date, filter_chat, filter_empty,
            data.get_system("jid_map_exists"))
    except sqlite3.OperationalError as e:
        logging.debug(
            f'Got sql error "{e}" in _execute_vcard_query_modern trying fallback.\n')
        rows = _execute_vcard_query_legacy(
            c, filter_date, filter_chat, filter_empty,
            data.get_system("jid_map_exists"))

    total_row_number = len(rows)

    # Create vCards directory if it doesn't exist
    path = os.path.join(media_folder, "vCards")
    Path(path).mkdir(parents=True, exist_ok=True)

    with tqdm(total=total_row_number, desc="Processing vCards", unit="vcard", leave=False) as pbar:
        for row in rows:
            _process_vcard_row(row, path, data, media_folder)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} vCards in {convert_time_unit(total_time)}")


def _determine_vcard_table(cursor, modern):
    """Determine the vCard table name based on the schema version."""
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('message_vcard', 'messages_vcards')"
    )
    existing = {row[0] for row in cursor}

    if not existing:
        raise ValueError("No vCard table found in the database.")
    if len(existing) == 1:
        return next(iter(existing))

    preferred = "message_vcard" if modern else "messages_vcards"
    fallback = "messages_vcards" if modern else "message_vcard"

    cursor.execute(f"SELECT COUNT(*) FROM {preferred}")
    if cursor.fetchone()[0] > 0:
        return preferred

    return fallback


def _execute_vcard_query_legacy(c, filter_date, filter_chat, filter_empty, jid_map_exists=False):
    """Execute vCard query for legacy WhatsApp database schema."""

    # Build the filter conditions
    date_filter = f'AND messages.timestamp {filter_date}' if filter_date is not None else ''
    empty_filter = get_cond_for_empty(
        filter_empty, "key_remote_jid", "messages.needs_push")
    include_filter = get_chat_condition(
        filter_chat[0], True, ["messages.key_remote_jid", "messages.remote_resource"], "jid", "android")
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["messages.key_remote_jid", "messages.remote_resource"], "jid", "android")

    remote_jid_sql, group_sender_sql = get_jid_map_sql(jid_map_exists)
    vcard_table = _determine_vcard_table(c, modern=False)
    query = f"""SELECT message_row_id,
                    {remote_jid_sql.selection} as key_remote_jid,
                    vcard,
                    messages.media_name,
                    {group_sender_sql.selection} as group_sender_jid
                FROM {vcard_table}
                    INNER JOIN messages
                        ON {vcard_table}.message_row_id = messages._id
                    INNER JOIN jid
                        ON messages.key_remote_jid = jid.raw_string
                    LEFT JOIN chat
                        ON chat.jid_row_id = jid._id
                    INNER JOIN jid jid_global
                        ON jid_global._id = chat.jid_row_id
                    LEFT JOIN jid jid_group
                        ON jid_group._id = messages.remote_resource
                    {remote_jid_sql.join}
             WHERE 1=1
                {empty_filter}
                {date_filter}
                {include_filter}
                {exclude_filter}
             ORDER BY messages.key_remote_jid ASC;"""
    c.execute(query)
    return c.fetchall()


def _execute_vcard_query_modern(c, filter_date, filter_chat, filter_empty, jid_map_exists=False):
    """Execute vCard query for modern WhatsApp database schema."""

    c.execute("SELECT 1 FROM message WHERE chat_row_id != -1 LIMIT 1")
    if c.fetchone() is None:
        raise sqlite3.OperationalError("message table is empty")

    # Build the filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid", "group_sender_jid"], "jid", "android")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid", "group_sender_jid"], "jid", "android")
    date_filter = f'AND message.timestamp {filter_date}' if filter_date is not None else ''
    empty_filter = get_cond_for_empty(
        filter_empty, "key_remote_jid", "broadcast")

    remote_jid_sql, group_sender_sql = get_jid_map_sql(jid_map_exists)
    vcard_table = _determine_vcard_table(c, modern=True)
    query = f"""SELECT message_row_id,
                {remote_jid_sql.selection} as key_remote_jid,
                vcard,
                message.text_data as media_name,
                {group_sender_sql.selection} as group_sender_jid
             FROM {vcard_table}
                INNER JOIN message
                    ON {vcard_table}.message_row_id = message._id
                LEFT JOIN chat
                    ON chat._id = message.chat_row_id
                INNER JOIN jid
                    ON jid._id = chat.jid_row_id
                INNER JOIN jid jid_global
                    ON jid_global._id = chat.jid_row_id
                LEFT JOIN jid jid_group
                    ON jid_group._id = message.sender_jid_row_id
                {remote_jid_sql.join}
            WHERE 1=1
                {empty_filter}
                {date_filter}
                {chat_filter_include}
                {chat_filter_exclude}
             ORDER BY message.chat_row_id ASC;"""
    c.execute(query)
    return c.fetchall()


def _get_vcard_file_path(path: str, file_name: str, vcard: bytes):
    """Return a path for this vCard that no different vCard already uses.

    vCard files are named after the contact's display name, so two different
    cards called e.g. "Alice" would otherwise share one file. An identical
    card reuses its existing file.
    """
    candidate = os.path.join(path, f"{file_name}.vcf")
    counter = 1
    while os.path.isfile(candidate):
        # Compare bytes: vCards use CRLF, which text mode would translate
        with open(candidate, "rb") as f:
            if f.read() == vcard:
                break
        candidate = os.path.join(path, f"{file_name}_{counter}.vcf")
        counter += 1
    return candidate


def _process_vcard_row(row, path, data, media_folder):
    """Process a single vCard row and save to file.

    The link is relative to media_folder, the pages' <base href>.
    """
    media_name = row["media_name"] if row["media_name"] is not None else "Undefined vCard File"
    file_name = "".join(x for x in media_name if x.isalnum())
    file_name = file_name.encode('utf-8')[:230].decode('utf-8', 'ignore')
    vcard_content = row["vcard"].encode('utf-8')
    file_path = _get_vcard_file_path(path, file_name, vcard_content)

    if not os.path.isfile(file_path):
        with open(file_path, "wb") as f:
            f.write(vcard_content)

    chat = data.get_chat(row["key_remote_jid"])
    message = chat.get_message(row["message_row_id"]) if chat is not None else None
    if message is None:
        logging.warning(
            f"vCard skipped, message {row['message_row_id']} in chat {row['key_remote_jid']} not found")
        return
    link = Markup(f'<a href="{escape(_to_html_media_path(file_path, media_folder))}">{escape(media_name)}</a>')
    if message.mime == "text/x-vcard" and message.data:
        # A message can carry several vCards; list them all.
        # Note: Repeatedly concatenating immutable Markup strings is technically O(N^2),
        # which has been investigated and intentionally kept as-is. WhatsApp caps bulk
        # contact sharing per message, so N is tiny in practice and disk I/O dominates.
        # Avoid adding buffering complexity unless a user opens an issue with a real bottleneck.
        message.data = message.data + Markup("<br>") + link
    else:
        message.data = (
            Markup("This media include the following vCard file(s):<br>")
            + link
        )
        message.mime = "text/x-vcard"
    message.meta = True


def calls(db, data, timezone_offset, filter_chat, filter_date):
    """Process call logs from WhatsApp database."""
    c = db.cursor()

    # Check if there are any calls that match the filter
    # The order matters here, modern query should be attempted first,
    # if it fails, we can be pretty sure that legacy one will work,
    # but not the other way around. This is because legacy query is
    # more simple and less likely to have issues with missing tables/columns.
    try:
        total_row_number = _get_calls_count_modern(c, filter_chat, filter_date)
    except sqlite3.OperationalError as e:
        total_row_number = _get_calls_count_legacy(c, filter_chat, filter_date)
    if total_row_number == 0:
        return

    logging.info(f"Processing calls...({total_row_number})", extra={
                 "clear": True})

    # Fetch call data
    # Again, we try modern query first and fallback to legacy if it fails,
    # for the same reasons as above.
    try:
        calls_data = _fetch_calls_data_modern(c, filter_chat, filter_date)
    except sqlite3.OperationalError as e:
        calls_data = _fetch_calls_data_legacy(c, filter_chat, filter_date)

    # Create a chat store for all calls
    chat = ChatStore(Device.ANDROID, "WhatsApp Calls")

    # Process each call
    with tqdm(total=total_row_number, desc="Processing calls", unit="call", leave=False) as pbar:
        while (content := _fetch_row_safely(calls_data)) is not None:
            _process_call_record(content, chat, data, timezone_offset)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']

    # Add the calls chat to the data
    data.add_chat("000000000000000", chat)
    logging.info(
        f"Processed {total_row_number} calls in {convert_time_unit(total_time)}")


def _get_calls_count_legacy(c, filter_chat, filter_date):
    """Get the count of call records that match the filter."""

    # Build the filter conditions
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid"])
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid"])
    date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''

    query = f"""SELECT count(),
                jid.raw_string as key_remote_jid
            FROM call_log
                INNER JOIN jid
                    ON call_log.jid_row_id = jid._id
                LEFT JOIN chat
                    ON call_log.jid_row_id = chat.jid_row_id
            WHERE 1=1
                {include_filter}
                {exclude_filter}
                {date_filter}"""
    c.execute(query)
    return c.fetchone()[0]


def _get_calls_count_modern(c, filter_chat, filter_date):
    """Get the count of call records that match the filter."""

    # Build the filter conditions
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid"])
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid"])
    date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''

    query = f"""SELECT count(),
                COALESCE(lid_global.raw_string, jid.raw_string) as key_remote_jid
            FROM call_log
                INNER JOIN jid
                    ON call_log.jid_row_id = jid._id
                LEFT JOIN chat
                    ON call_log.jid_row_id = chat.jid_row_id
                LEFT JOIN jid_map as jid_map_global
                    ON chat.jid_row_id = jid_map_global.lid_row_id
                LEFT JOIN jid lid_global
                    ON jid_map_global.jid_row_id = lid_global._id
            WHERE 1=1
                {include_filter}
                {exclude_filter}
                {date_filter}"""
    c.execute(query)
    return c.fetchone()[0]


def _fetch_calls_data_legacy(c, filter_chat, filter_date):
    """Fetch call data from the database."""

    # Build the filter conditions
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid"])
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid"])
    date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''

    query = f"""SELECT call_log._id,
                    jid.raw_string as key_remote_jid,
                    from_me,
                    call_id,
                    timestamp,
                    video_call,
                    duration,
                    call_result,
                    bytes_transferred,
                    chat.subject as chat_subject
            FROM call_log
                INNER JOIN jid
                    ON call_log.jid_row_id = jid._id
                LEFT JOIN chat
                    ON call_log.jid_row_id = chat.jid_row_id
            WHERE 1=1
                {include_filter}
                {exclude_filter}
                {date_filter}"""
    c.execute(query)
    return c


def _fetch_calls_data_modern(c, filter_chat, filter_date):
    """Fetch call data from the database."""

    # Build the filter conditions
    include_filter = get_chat_condition(
        filter_chat[0], True, ["key_remote_jid"])
    exclude_filter = get_chat_condition(
        filter_chat[1], False, ["key_remote_jid"])
    date_filter = f'AND timestamp {filter_date}' if filter_date is not None else ''

    query = f"""SELECT call_log._id,
                    COALESCE(lid_global.raw_string, jid.raw_string) as key_remote_jid,
                    from_me,
                    call_id,
                    timestamp,
                    video_call,
                    duration,
                    call_result,
                    bytes_transferred,
                    chat.subject as chat_subject
            FROM call_log
                INNER JOIN jid
                    ON call_log.jid_row_id = jid._id
                LEFT JOIN chat
                    ON call_log.jid_row_id = chat.jid_row_id
                LEFT JOIN jid_map as jid_map_global
                    ON chat.jid_row_id = jid_map_global.lid_row_id
                LEFT JOIN jid lid_global
                    ON jid_map_global.jid_row_id = lid_global._id
            WHERE 1=1
                {include_filter}
                {exclude_filter}
                {date_filter}"""
    c.execute(query)
    return c


def _process_call_record(content, chat, data, timezone_offset):
    """Process a single call record and add it to the chat."""
    call = Message(
        from_me=content["from_me"],
        timestamp=content["timestamp"],
        time=content["timestamp"],
        key_id=content["call_id"],
        timezone_offset=timezone_offset,
        received_timestamp=None,  # TODO: Add timestamp
        read_timestamp=None  # TODO: Add timestamp
    )

    # Get caller/callee name
    _jid = content["key_remote_jid"]
    name = data.get_chat(
        _jid).name if _jid in data else content["chat_subject"] or None
    if _jid is not None and "@" in _jid:
        fallback = _jid.split('@')[0]
    else:
        fallback = None
    call.sender = name or fallback

    # Set metadata
    call.meta = True

    # Construct call description based on call type and result
    call.data = _construct_call_description(content, call)

    # Add call to chat
    chat.add_message(content["_id"], call)


def _construct_call_description(content, call):
    """Construct a description of the call based on its type and result."""
    description = (
        f"A {'video' if content['video_call'] else 'voice'} "
        f"call {'to' if call.from_me else 'from'} "
        f"{call.sender} was "
    )
    outcome = _call_outcome(
        content['call_result'], call.from_me, content['duration'], content['bytes_transferred'])
    return f"{description}{outcome}."


def _call_outcome(call_result, from_me, duration, bytes_transferred):
    """Describe how a call ended, e.g. "missed" or "initiated and lasted for ..."."""
    if call_result in (0, 4, 7):
        return "cancelled" if from_me else "missed"
    elif call_result == 2:
        return "not answered" if from_me else "missed"
    elif call_result == 3:
        return "unavailable"
    elif call_result == 5:
        call_time = convert_time_unit(duration)
        call_bytes = bytes_to_readable(bytes_transferred)
        return (
            f"initiated and lasted for {call_time} "
            f"with {call_bytes} data transferred"
        )
    else:
        return "in an unknown state"


def polls(db, data, date_filter, chat_filter, empty_filter):
    """Placeholder for future polls processing implementation."""
    return

# TODO: Marked for enhancement on multi-threaded processing

# TODO: Move to a standalone module in the future
_DEFAULT_MAX_HTML_WORKERS = 4
_DEFAULT_RENDERING = rendering
_DEFAULT_SETUP_TEMPLATE = setup_template
_WORKER_TEMPLATE = None


@dataclass(frozen=True)
class _RenderTask:
    contact: str
    chat: ChatStore
    safe_file_name: str
    name: str
    output_folder: str
    w3css: str | Markup
    tailwindcss: str | Markup
    embed_css: bool
    maximum_size: int | None
    headline: str | None


def _init_render_worker(template_path, no_avatar, experimental):
    """Initialize the Jinja2 template once per worker process."""
    global _WORKER_TEMPLATE
    _WORKER_TEMPLATE = setup_template(template_path, no_avatar, experimental)


def _render_chat_with_template(task: _RenderTask, template):
    """Render a single chat (or its paginated pages) using the given template."""
    if task.maximum_size is not None:
        _generate_paginated_chat(
            task.chat,
            task.safe_file_name,
            task.name,
            task.contact,
            task.output_folder,
            template,
            task.w3css,
            task.tailwindcss,
            task.embed_css,
            task.maximum_size,
            task.headline,
        )
    else:
        _generate_single_chat(
            task.chat,
            task.safe_file_name,
            task.name,
            task.contact,
            task.output_folder,
            template,
            task.w3css,
            task.tailwindcss,
            task.embed_css,
            task.headline,
        )


def _render_chat_task(task: _RenderTask) -> str:
    """Worker entrypoint for rendering a single chat task."""
    _render_chat_with_template(task, _WORKER_TEMPLATE)
    return task.safe_file_name


def _resolve_worker_count(task_count: int, max_workers: int | None = None) -> int:
    """Determine bounded worker count for parallel HTML rendering."""
    if task_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 1
    if max_workers is None:
        return min(cpu_count, task_count, _DEFAULT_MAX_HTML_WORKERS)
    if max_workers <= 1:
        return 1
    return min(cpu_count, max_workers, task_count)


def create_html(
    data,
    output_folder,
    template=None,
    embedded=False,
    offline_static: str | None = None,
    maximum_size=None,
    no_avatar=False,
    experimental=False,
    headline=None,
    embed_css=False,
    max_workers: int | None = None,
):
    """Generate HTML chat files from data."""
    # Fail fast here before workers write
    if headline is not None and "??" not in headline:
        raise ValueError("Headline must contain '??' to replace with name")

    # Create output directory (including parents) before workers write
    os.makedirs(output_folder, exist_ok=True)

    w3css = get_status_location(output_folder, offline_static)
    tailwindcss = get_tailwind_location(output_folder, offline_static, embed_css)
    used_file_names = set()
    tasks: list[_RenderTask] = []

    for contact in data:
        current_chat = data.get_chat(contact)
        if len(current_chat) == 0:
            # Skip empty chats
            continue

        safe_file_name, name = get_file_name(contact, current_chat)
        safe_file_name = _get_unique_html_name(safe_file_name, used_file_names)
        tasks.append(
            _RenderTask(
                contact=contact,
                chat=current_chat,
                safe_file_name=safe_file_name,
                name=name,
                output_folder=output_folder,
                w3css=w3css,
                tailwindcss=tailwindcss,
                embed_css=embed_css,
                maximum_size=maximum_size,
                headline=headline,
            )
        )

    # Dispatch largest chats first so heavy threads do not straggle at the end
    tasks.sort(key=lambda task: len(task.chat), reverse=True)
    worker_count = _resolve_worker_count(len(tasks), max_workers)
    use_parallel = (
        worker_count > 1
        and rendering is _DEFAULT_RENDERING
        and setup_template is _DEFAULT_SETUP_TEMPLATE
    )

    with tqdm(total=len(tasks), desc="Generating HTML", unit="file", leave=False) as pbar:
        if use_parallel:
            with ProcessPoolExecutor(
                max_workers=worker_count,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_render_worker,
                initargs=(template, no_avatar, experimental),
            ) as executor:
                futures = [executor.submit(_render_chat_task, task) for task in tasks]
                for future in as_completed(futures):
                    future.result()
                    pbar.update(1)
        else:
            compiled_template = setup_template(template, no_avatar, experimental)
            for task in tasks:
                _render_chat_with_template(task, compiled_template)
                pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Generated {len(tasks)} chats in {convert_time_unit(total_time)}")

    if maximum_size is None:
        warn_about_large_html_files(output_folder)


def _get_unique_html_name(file_name, used_names):
    """Return a filename that is unique among chats in this export."""
    name = file_name
    counter = 1
    while name.casefold() in used_names:
        name = f"{file_name}_{counter}"
        counter += 1

    used_names.add(name.casefold())
    return name


def _generate_single_chat(
    current_chat,
    safe_file_name,
    name,
    contact,
    output_folder,
    template,
    w3css,
    tailwindcss,
    embed_css,
    headline,
):
    """Generate a single HTML file for a chat."""
    output_file_name = f"{output_folder}/{safe_file_name}.html"
    rendering(
        output_file_name,
        template,
        name,
        current_chat.values(),
        contact,
        w3css,
        tailwindcss,
        embed_css,
        current_chat,
        headline,
        False
    )


def _generate_paginated_chat(
    current_chat,
    safe_file_name,
    name,
    contact,
    output_folder,
    template,
    w3css,
    tailwindcss,
    embed_css,
    maximum_size,
    headline,
):
    """Generate multiple HTML files for a chat when pagination is required."""
    current_size = 0
    current_page = 1
    render_box = []

    # Use default maximum size if set to 0
    if maximum_size == 0:
        maximum_size = MAX_SIZE

    last_msg = current_chat.get_last_message().key_id

    def render_page(page, messages, is_last):
        """Write one page; a chat that fits on one page keeps its plain file name."""
        if is_last and page == 1:
            output_file_name = f"{output_folder}/{safe_file_name}.html"
        else:
            output_file_name = f"{output_folder}/{safe_file_name}-{page}.html"
        rendering(
            output_file_name,
            template,
            name,
            messages,
            contact,
            w3css,
            tailwindcss,
            embed_css,
            current_chat,
            headline,
            next=False if is_last else f"{safe_file_name}-{page + 1}.html",
            previous=f"{safe_file_name}-{page - 1}.html" if page > 1 else False
        )

    for message in current_chat.values():
        # Calculate message size
        if message.data is not None and not message.meta and not message.media:
            current_size += len(message.data) + ROW_SIZE
        else:
            current_size += ROW_SIZE + 100  # Assume media and meta HTML are 100 bytes

        if current_size > maximum_size:
            # Create a new page
            render_page(current_page, render_box, is_last=False)
            render_box = [message]
            current_size = 0
            current_page += 1
        else:
            render_box.append(message)
        if message.key_id == last_msg:
            # Last message, create final page (also when it started a new page)
            render_page(current_page, render_box, is_last=True)


def create_txt(data, output):
    """Generate text files from chat data."""
    os.makedirs(output, exist_ok=True)
    used_names = set()
    output = os.path.realpath(output)

    for jik, chat in data.items():
        if len(chat) == 0:
            continue

        # Determine file name
        if chat.name is not None:
            contact = chat.name.replace('/', '')
        else:
            contact = jik.replace('+', '')

        file_name = _get_unique_txt_name(_safe_txt_name(contact, jik), jik, used_names)
        output_file = sanitize_path_join(output, f"{file_name}.txt")

        with open(output_file, "w", encoding="utf8") as f:
            for message in chat.values():
                # Skip metadata in text format
                if message.meta and message.mime != "media":
                    continue

                # Format the message
                formatted_message = _format_message_for_txt(message, contact)
                f.write(f"{formatted_message}\n")


_TXT_FORBIDDEN = set('\\/:*?"<>|')
_TXT_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_CLEAN_TABLE = str.maketrans("", "", "".join(_TXT_FORBIDDEN) + "".join(map(chr, range(32))))


def _safe_txt_name(name, jik):
    """Return a file name that every common file system accepts, keeping the chat name readable.

    Characters Windows does not allow in file names (\\ / : * ? " < > | and control characters) are
    removed, as are the spaces and dots at the end, which Windows drops silently. A device name such
    as CON gets an underscore, and an empty result falls back to the chat's JID.
    """
    clean = (
        name.translate(_CLEAN_TABLE).strip().rstrip(" .")
        or jik.translate(_CLEAN_TABLE).strip().rstrip(" .")
    )

    if clean.split(".")[0].strip().upper() in _TXT_RESERVED:
        return f"{clean}_"

    return clean


def _get_unique_txt_name(contact, jik, used_names):
    """Return a text file name that is not used by another chat."""
    name = contact
    if name.casefold() in used_names:
        clean_jid = ''.join(char for char in jik if char not in r'\/:*?"<>|')
        name = f"{contact}-{clean_jid}"

    base_name = name
    counter = 2
    while name.casefold() in used_names:
        name = f"{base_name}-{counter}"
        counter += 1

    used_names.add(name.casefold())
    return name


def _format_message_for_txt(message, contact):
    """Format a message for text output."""
    date = _date_from_timestamp(message.timestamp)

    # Determine the sender name
    if message.from_me:
        name = "You"
    else:
        name = message.sender if message.sender else contact

    date_prefix = f"{date} " if date is not None else ""
    prefix = f"[{date_prefix}{message.time}] {name}: "
    prefix_length = len(prefix)

    # Handle different message types
    if message.media and ("/" in message.mime or message.mime == "media"):
        if message.data in ("The media is missing", "The media has not been downloaded"):
            message_text = f"<{message.data}>"
        else:
            message_text = f"<media file in {message.data}>"
    else:
        if message.data is None:
            message_text = ""
        else:
            message_text = message.data.replace(
                '<br>', f'\n{" " * prefix_length}')

    # Add caption if present
    if message.caption is not None:
        message_text += "\n" + ' ' * \
            len(prefix) + message.caption.replace('<br>',
                                                  f'\n{" " * prefix_length}')

    return f"{prefix}{message_text}"
