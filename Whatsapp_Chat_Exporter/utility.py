from __future__ import annotations
import logging
import sqlite3
from dataclasses import dataclass
from Whatsapp_Chat_Exporter.bplist import BPListReader
import jinja2
import json
import os
import time
import unicodedata
import shutil
import base64
import hashlib
import hmac
import ntpath
import posixpath
from functools import lru_cache
from markupsafe import Markup, escape
from datetime import datetime, date
from enum import IntEnum
from tqdm import tqdm
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Timing
from Whatsapp_Chat_Exporter.sanitizer import sanitize_except
from typing import Any
from enum import StrEnum, IntEnum
from pathlib import Path
from contextlib import closing

MAX_SIZE = 4 * 1024 * 1024  # Default 4MB
LARGE_HTML_SIZE = 25 * 1024 * 1024  # Browsers may not display files much larger than this in full
ROW_SIZE = 0x3D0
_TAILWIND_URL = "https://cdnjs.cloudflare.com/ajax/libs/tailwindcss-browser/4.3.5/index.global.min.js"
_TAILWIND_SHA512 = "sha512-xCs21RNfgPY1W7cfdGRgRrPeXBUEYMc2sOngj6u7tWum4FtlCIRmFpDBUZ8pJUVeV3rSnPIHeqkhOawpfqM3Dg=="
SIZE_PREFIXES = "KMGTPEZY"
_ALLOWED_SUFFIXES = frozenset({"lid", "s.whatsapp.net"})


def _download(url: str) -> bytes:
    """Download url, naming the exporter as the User-Agent.

    Some hosts, such as w3schools, reject Python's default User-Agent with HTTP 403.
    """
    import urllib.request
    from importlib.metadata import PackageNotFoundError, version
    try:
        user_agent = f"WhatsApp-Chat-Exporter/{version('whatsapp_chat_exporter')}"
    except PackageNotFoundError:
        user_agent = "WhatsApp-Chat-Exporter"
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request) as resp:
        return resp.read()


def convert_time_unit(time_second: int | float) -> str:
    """Converts a time duration in seconds to a human-readable string.

    Args:
        time_second: The time duration in seconds.

    Returns:
        str: A human-readable string representing the time duration.
    """
    if time_second < 1:
        return "less than a second"

    total_seconds = int(time_second)
    if total_seconds == 1:
        return "a second"

    days, rem = divmod(total_seconds, 86_400)
    hours, rem = divmod(rem, 3_600)
    minutes, seconds = divmod(rem, 60)

    parts = []
    if days:
        parts.append(f"{days} day" if days == 1 else f"{days} days")
    if hours:
        parts.append(f"{hours} hour" if hours == 1 else f"{hours} hours")
    if minutes:
        parts.append(f"{minutes} minute" if minutes == 1 else f"{minutes} minutes")
    if seconds:
        parts.append(f"{seconds} second" if seconds == 1 else f"{seconds} seconds")

    return " ".join(parts)


def bytes_to_readable(size_bytes: int) -> str:
    """Converts a file size in bytes to a human-readable string with units.

    From https://stackoverflow.com/a/14822210/9478891
    Authors: james-sapam & other contributors
    Licensed under CC BY-SA 3.0
    See git commit logs for changes, if any.

    Args:
        size_bytes: The file size in bytes.

    Returns:
        A human-readable string representing the file size.
    """
    if size_bytes < 1024:
        return f"{size_bytes} B"

    idx = min((size_bytes.bit_length() - 1) // 10 - 1, len(SIZE_PREFIXES) - 1)
    value = round(size_bytes / (1024 ** (idx + 1)), 2)
    return f"{value} {SIZE_PREFIXES[idx]}B"

def readable_to_bytes(size_str: str) -> int:
    """Converts a human-readable file size string to bytes.

    Args:
        size_str: The human-readable file size string (e.g., "1024KB", "1MB", "2GB").

    Returns:
        The file size in bytes.

    Raises:
        ValueError: If the input string is invalid.
    """
    size_str = size_str.upper().strip()
    if size_str.isdecimal():
        # If the string is purely numeric, assume it's in bytes
        return int(size_str)

    multiplier = 1
    if size_str.endswith("B"):
        size_str = size_str[:-1]
        if size_str and (idx := SIZE_PREFIXES.find(size_str[-1])) != -1:
            multiplier = 1024 ** (idx + 1)
            size_str = size_str[:-1]
        size_str = size_str.rstrip()

    head, _, tail = size_str.partition(".")
    if not head.isdecimal() or (tail and not tail.isdecimal()):
        raise ValueError(
            "Invalid size format for size_str. Expected format like '10MB', '1024GB', or '512'."
        )

    return int(float(size_str) * multiplier)


_DEFAULT_DATETIME = datetime
_DATE_CACHE_SIZE = 1024


@lru_cache(maxsize=_DATE_CACHE_SIZE)
def _date_from_timestamp_cached(timestamp: int | float, tzname: tuple[str, str]) -> date | None:
    try:
        return datetime.fromtimestamp(timestamp).date()
    except (OSError, OverflowError, ValueError):
        return None


def _date_from_timestamp(timestamp: int | float) -> date | None:
    """System-local date for a timestamp, or None when the platform cannot render it.

    TODO Note: once the tree is no longer frozen, prefer re-expressing this and the
    media_timestamp epoch fallback on top of one shared safe_fromtimestamp
    primitive instead of separate per-module guards.
    """
    if datetime is _DEFAULT_DATETIME:
        return _date_from_timestamp_cached(timestamp, time.tzname)
    try:
        return datetime.fromtimestamp(timestamp).date()
    except (OSError, OverflowError, ValueError):
        return None


def determine_day(last: int, current: int) -> date | None:
    """Determines if the day has changed between two timestamps. Exposed to Jinja's environment.

    Args:
        last: The timestamp of the previous message.
        current: The timestamp of the current message.

    Returns:
        The date of the current message if it's a different day than the last message,
        otherwise None. Also None when either timestamp cannot be rendered as a date,
        in which case no separator is shown.
    
    Notes:
        TODO: The current behavior fix the crash but may not be canonical to WhatsApp.
    """
    if last == current:
        return None
    _last = _date_from_timestamp(last)
    _current = _date_from_timestamp(current)
    if _last is None or _current is None or _last == _current:
        return None
    return _current


def check_update(include_beta: bool = False) -> int:
    import urllib.request
    import json
    import importlib
    from sys import platform
    from packaging import version

    PACKAGE_JSON = "https://pypi.org/pypi/whatsapp-chat-exporter/json"
    try:
        raw = urllib.request.urlopen(PACKAGE_JSON)
    except Exception:
        logging.error("Failed to check for updates.")
        return 1
    else:
        with raw:
            package_info = json.load(raw)
            if include_beta:
                all_versions = [version.parse(
                    v) for v in package_info["releases"].keys()]
                latest_version = max(
                    all_versions, key=lambda v: (v.release, v.pre))
            else:
                latest_version = version.parse(package_info["info"]["version"])
            current_version = version.parse(
                importlib.metadata.version("whatsapp_chat_exporter"))
            if current_version < latest_version:
                logging.info(
                    "===============Update===============\n"
                    "A newer version of WhatsApp Chat Exporter is available.\n"
                    f"Current version: {current_version}\n"
                    f"Latest version: {latest_version}"
                )
                pip_cmd = "pip" if platform == "win32" else "pip3"
                logging.info(
                    f"Update with: {pip_cmd} install --upgrade whatsapp-chat-exporter {'--pre' if include_beta else ''}")
                logging.info("====================================")
            else:
                logging.info(
                    "You are using the latest version of WhatsApp Chat Exporter.")
    return 0


def warn_about_large_html_files(output_folder: str) -> None:
    """Warn about HTML files in the output folder that browsers may not display in full."""
    large_files: list[tuple[str, int]] = []
    with os.scandir(output_folder) as entries:
        for entry in entries:
            if not entry.name.endswith(".html") or not entry.is_file():
                continue
            file_size = entry.stat().st_size
            if file_size > LARGE_HTML_SIZE:
                large_files.append((entry.name, file_size))
    large_files.sort(key=lambda item: item[1], reverse=True)

    if large_files:
        listing = "\n".join(f"  {name} ({bytes_to_readable(size)})" for name, size in large_files)
        logging.warning(
            f"{len(large_files)} chat(s) produced a very large HTML file, "
            f"which browsers may not display in full:\n{listing}\n"
            "Re-run with --size 0 to split large chats into smaller files."
        )


def rendering(
    output_file_name,
    template,
    name,
    msgs,
    contact,
    w3css,
    tailwindcss,
    embed_css,
    chat,
    headline,
    next=False,
    previous=False
):
    if chat.their_avatar_thumb is None and chat.their_avatar is not None:
        their_avatar_thumb = chat.their_avatar
    else:
        their_avatar_thumb = chat.their_avatar_thumb
    if "??" not in headline:
        raise ValueError("Headline must contain '??' to replace with name")
    headline = headline.replace("??", name)
    # Create a temporary lookup map only at render-time;
    # media preview in reply is a UI-specific concern and
    # is ignored by the core database processing
    with open(output_file_name, "w", encoding="utf-8") as f:
        template.stream(
            name=name,
            msgs=msgs,
            my_avatar=chat.my_avatar,
            their_avatar=chat.their_avatar,
            their_avatar_thumb=their_avatar_thumb,
            w3css=w3css,
            tailwindcss=tailwindcss,
            embed_css=embed_css,
            next=next,
            previous=previous,
            status=chat.status,
            media_base=chat.media_base,
            headline=headline,
            msg_map={m.key_id: m for m in msgs}.get,
        ).dump(f)



class Device(StrEnum):
    IOS = "ios"
    ANDROID = "android"
    EXPORTED = "exported"


def import_from_json(json_file: str, data: ChatCollection):
    """Imports chat data from a JSON file into the data dictionary.

    Args:
        json_file: The path to the JSON file.
        data: The dictionary to store the imported chat data.
    """
    with open(json_file, encoding="utf-8") as f:
        temp_data = json.loads(f.read())
    total_row_number = len(tuple(temp_data.keys()))
    with tqdm(total=total_row_number, desc="Importing chats from JSON", unit="chat", leave=False) as pbar:
        for jid, chat_data in temp_data.items():
            chat = ChatStore.from_json(chat_data)
            data.add_chat(jid, chat)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Imported {total_row_number} chats from JSON in {convert_time_unit(total_time)}")


class IncrementalMerger:
    """Handles incremental merging of WhatsApp chat exports."""

    def __init__(self, pretty_print_json: int, avoid_encoding_json: bool):
        """Initialize the merger with JSON formatting options.

        Args:
            pretty_print_json: JSON indentation level.
            avoid_encoding_json: Whether to avoid ASCII encoding.
        """
        self.pretty_print_json = pretty_print_json
        self.avoid_encoding_json = avoid_encoding_json

    def _get_json_files(self, source_dir: str) -> list[str]:
        """Get list of JSON files from source directory.

        Args:
            source_dir: Path to the source directory.

        Returns:
            List of JSON filenames.

        Raises:
            SystemExit: If no JSON files are found.
        """
        json_files = [f for f in os.listdir(source_dir) if f.endswith('.json')]
        if not json_files:
            logging.error("No JSON files found in the source directory.")
            raise SystemExit(1)

        logging.debug("JSON files found:", json_files)
        return json_files

    def _copy_new_file(self, source_path: str, target_path: str, target_dir: str, json_file: str) -> None:
        """Copy a new JSON file to target directory.

        Args:
            source_path: Path to source file.
            target_path: Path to target file.
            target_dir: Target directory path.
            json_file: Name of the JSON file.
        """
        logging.info(f"Copying '{json_file}' to target directory...")
        os.makedirs(target_dir, exist_ok=True)
        shutil.copy2(source_path, target_path)

    def _load_chat_data(self, file_path: str) -> dict[str, Any]:
        """Load JSON data from file.

        Args:
            file_path: Path to JSON file.

        Returns:
            Loaded JSON data.
        """
        with open(file_path, encoding="utf-8") as file:
            return json.load(file)

    def _parse_chats_from_json(self, data: dict[str, Any]) -> dict[str, Any]:
        """Parse JSON data into ChatStore objects.

        Args:
            data: Raw JSON data.

        Returns:
            Dictionary of JID to ChatStore objects.
        """
        return {jid: ChatStore.from_json(chat) for jid, chat in data.items()}

    def _merge_chat_stores(self, source_chats: dict[str, Any], target_chats: dict[str, Any]) -> dict[str, Any]:
        """Merge source chats into target chats.

        Args:
            source_chats: Source ChatStore objects.
            target_chats: Target ChatStore objects.

        Returns:
            Merged ChatStore objects.
        """
        for jid, chat in source_chats.items():
            if jid in target_chats:
                target_chats[jid].merge_with(chat)
            else:
                target_chats[jid] = chat
        return target_chats

    def _serialize_chats(self, chats: dict[str, Any]) -> dict[str, Any]:
        """Serialize ChatStore objects to JSON format.

        Args:
            chats: Dictionary of ChatStore objects.

        Returns:
            Serialized JSON data.
        """
        return {jid: chat.to_json() for jid, chat in chats.items()}

    def _has_changes(self, merged_data: dict[str, Any], original_data: dict[str, Any]) -> bool:
        """Check if merged data differs from original data.

        Args:
            merged_data: Merged JSON data.
            original_data: Original JSON data.

        Returns:
            True if changes detected, False otherwise.
        """
        return json.dumps(merged_data, sort_keys=True) != json.dumps(original_data, sort_keys=True)

    def _save_merged_data(self, target_path: str, merged_data: dict[str, Any]) -> None:
        """Save merged data to target file.

        Args:
            target_path: Path to target file.
            merged_data: Merged JSON data.
        """
        with open(target_path, 'w', encoding="utf-8") as merged_file:
            json.dump(
                merged_data,
                merged_file,
                indent=self.pretty_print_json,
                ensure_ascii=not self.avoid_encoding_json,
            )

    def _merge_json_file(self, source_path: str, target_path: str, json_file: str) -> None:
        """Merge a single JSON file.

        Args:
            source_path: Path to source file.
            target_path: Path to target file.
            json_file: Name of the JSON file.
        """
        logging.info(f"Merging '{json_file}' with existing file in target directory...", extra={
                     "clear": True})

        source_data = self._load_chat_data(source_path)
        target_data = self._load_chat_data(target_path)

        source_chats = self._parse_chats_from_json(source_data)
        target_chats = self._parse_chats_from_json(target_data)

        merged_chats = self._merge_chat_stores(source_chats, target_chats)
        merged_data = self._serialize_chats(merged_chats)

        if self._has_changes(merged_data, target_data):
            logging.info(
                f"Changes detected in '{json_file}', updating target file...")
            self._save_merged_data(target_path, merged_data)
        else:
            logging.info(
                f"No changes detected in '{json_file}', skipping update.")

    def _should_copy_media_file(self, source_file: str, target_file: str) -> bool:
        """Check if media file should be copied.

        Args:
            source_file: Path to source media file.
            target_file: Path to target media file.

        Returns:
            True if file should be copied, False otherwise.
        """
        return not os.path.exists(target_file) or os.path.getmtime(source_file) > os.path.getmtime(target_file)

    def _merge_media_directories(self, source_dir: str, target_dir: str, media_dir: str) -> None:
        """Merge media directories from source to target.

        Args:
            source_dir: Source directory path.
            target_dir: Target directory path.
            media_dir: Media directory name.
        """
        source_media_path = os.path.join(source_dir, media_dir)
        target_media_path = os.path.join(target_dir, media_dir)

        logging.info(
            f"Merging media directories. Source: {source_media_path}, target: {target_media_path}")

        if not os.path.exists(source_media_path):
            return

        for root, _, files in os.walk(source_media_path):
            relative_path = os.path.relpath(root, source_media_path)
            target_root = os.path.join(target_media_path, relative_path)
            os.makedirs(target_root, exist_ok=True)

            for file in files:
                source_file = os.path.join(root, file)
                target_file = os.path.join(target_root, file)

                if self._should_copy_media_file(source_file, target_file):
                    logging.debug(
                        f"Copying '{source_file}' to '{target_file}'...")
                    shutil.copy2(source_file, target_file)

    def merge(self, source_dir: str, target_dir: str, media_dir: str) -> None:
        """Merge JSON files and media from source to target directory.

        Args:
            source_dir: The path to the source directory containing JSON files.
            target_dir: The path to the target directory to merge into.
            media_dir: The path to the media directory.
        """
        json_files = self._get_json_files(source_dir)

        logging.info("Starting incremental merge process...")
        for json_file in json_files:
            source_path = os.path.join(source_dir, json_file)
            target_path = os.path.join(target_dir, json_file)

            if not os.path.exists(target_path):
                self._copy_new_file(source_path, target_path,
                                    target_dir, json_file)
            else:
                self._merge_json_file(source_path, target_path, json_file)

        self._merge_media_directories(source_dir, target_dir, media_dir)


def incremental_merge(source_dir: str, target_dir: str, media_dir: str, pretty_print_json: int, avoid_encoding_json: bool) -> None:
    """Wrapper for merging JSON files from the source directory into the target directory.

    Args:
        source_dir: The path to the source directory containing JSON files.
        target_dir: The path to the target directory to merge into.
        media_dir: The path to the media directory.
        pretty_print_json: JSON indentation level.
        avoid_encoding_json: Whether to avoid ASCII encoding.
    """
    merger = IncrementalMerger(pretty_print_json, avoid_encoding_json)
    merger.merge(source_dir, target_dir, media_dir)


def get_file_name(contact: str, chat: ChatStore) -> tuple[str, str]:
    """Generates a sanitized filename and contact name for a chat.

    Args:
        contact: The contact identifier (e.g., a phone number or group ID).
        chat: The ChatStore object for the chat.

    Returns:
        A tuple containing the sanitized filename and the contact name.

    Raises:
        ValueError: If the contact format is unexpected.
    """
    if "@" not in contact and contact not in ("000000000000000", "000000000000001", "ExportedChat"):
        raise ValueError("Unexpected contact format: " + contact)
    phone_number = contact.split('@')[0]
    if "-" in contact and chat.name is not None:
        file_name = ""
    else:
        file_name = phone_number

    if chat.name is not None:
        if file_name != "":
            file_name += "-"
        file_name += chat.name.replace("/", "-").replace("\\", "-")
        name = chat.name
    else:
        name = phone_number

    return safe_name(file_name), name


def get_cond_for_empty(enable: bool, jid_field: str, broadcast_field: str) -> str:
    """Generates a SQL condition for filtering empty chats.

    Args:
        enable: True to include non-empty chats, False to include empty chats.
        jid_field: The name of the JID field in the SQL query.
        broadcast_field: The column name of the broadcast field in the SQL query.

    Returns:
        A SQL condition string.
    """
    return f"AND (chat.hidden=0 OR {jid_field}='status@broadcast' OR {broadcast_field}>0)" if enable else ""


def _get_group_condition(jid: str, platform: str) -> str:
    """Generate platform-specific group identification condition.

    Args:
        jid: The JID column name.
        platform: The platform ("android" or "ios").

    Returns:
        SQL condition string for group identification.

    Raises:
        ValueError: If platform is not supported.
    """
    if platform == "android":
        return f"{jid}.type == 1"
    elif platform == "ios":
        return f"{jid} IS NOT NULL"
    else:
        raise ValueError(
            "Only android and ios are supported for argument platform if jid is not None")


# Chat Filter
ChatFilter = list[str | tuple[str, bool]]


def _group_name_pattern(name: str) -> str:
    """Build a LIKE pattern that matches name, treating LIKE metacharacters literally."""
    escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def find_group_jids_by_name(db, args, name: str) -> set[str]:
    """Find the JIDs of group chats whose name matches name.

    Group subjects are stored in the chat table on Android and in
    ZWACHATSESSION on iOS. Older Android exports may only carry them in
    wa_contacts, so the contact database is also consulted as a fallback.
    """
    pattern = _group_name_pattern(name)
    jids = set()

    if args.android:
        queries = [(
            """SELECT jid.raw_string AS jid
               FROM chat
                   INNER JOIN jid ON chat.jid_row_id = jid._id
               WHERE jid.type == 1 AND chat.subject LIKE ? ESCAPE '\\'""",
            (pattern,),
        )]
    else:
        queries = [(
            """SELECT ZCONTACTJID AS jid
               FROM ZWACHATSESSION
               WHERE ZGROUPINFO IS NOT NULL AND ZPARTNERNAME LIKE ? ESCAPE '\\'""",
            (pattern,),
        )]

    for query, parameters in queries:
        try:
            jids.update(row["jid"] for row in db.execute(query, parameters) if row["jid"])
        except sqlite3.OperationalError as e:
            logging.debug(
                f'Got sql error "{e}" while resolving the group name "{name}".')

    if args.android:
        contact_db = args.wa if args.wa else "wa.db"
        if os.path.isfile(contact_db):
            try:
                with sqlite3.connect(f"file:{contact_db}?mode=ro", uri=True) as contacts:
                    contacts.row_factory = sqlite3.Row
                    contacts.text_factory = lambda b: b.decode(
                        encoding="utf-8", errors="replace")
                    jids.update(
                        row["jid"] for row in contacts.execute(
                            """SELECT jid FROM wa_contacts
                               WHERE jid LIKE '%@g.us'
                                   AND COALESCE(display_name, wa_name) LIKE ? ESCAPE '\\'""",
                            (pattern,)) if row["jid"])
            except sqlite3.Error as e:
                logging.debug(
                    f'Got sql error "{e}" while resolving the group name "{name}" in the contact database.')

    return jids


def _resolve_filter_entries(
    db, args, phones: list[str] | None, group_names: list[str] | None
) -> ChatFilter | None:
    """Combine phone numbers with group JIDs resolved from group names."""
    entries: ChatFilter = list(phones or [])

    for name in group_names or []:
        jids = find_group_jids_by_name(db, args, name)
        if not jids:
            logging.warning(f'No group chat matches the name "{name}".')
            continue
        entries.extend((jid, True) for jid in sorted(jids))

    return entries or None


def get_reactions_selection(jid_map_exists: bool) -> OptionalSQL:
    """Returns the SQL selection and join for reaction sender/chat JID mappings."""
    if not jid_map_exists:
            return OptionalSQL(
                selection="""jid.raw_string as sender_jid_raw,
                    chat_jid.raw_string as chat_jid_raw""",
                join="",
            )

    return OptionalSQL(
        selection="""COALESCE(sender_pn.raw_string, jid.raw_string) as sender_jid_raw,
            COALESCE(chat_pn.raw_string, chat_jid.raw_string) as chat_jid_raw""",
        join="""LEFT JOIN jid_map AS sender_map
            ON message_add_on.sender_jid_row_id = sender_map.lid_row_id
        LEFT JOIN jid sender_pn
            ON sender_map.jid_row_id = sender_pn._id
        LEFT JOIN jid_map AS chat_map
            ON chat.jid_row_id = chat_map.lid_row_id
        LEFT JOIN jid chat_pn
            ON chat_map.jid_row_id = chat_pn._id"""
    )
    

def build_chat_filter(db, args) -> tuple[list[str | tuple[str, bool]] | None, list[str | tuple[str, bool]] | None]:
    """Build chat filter entries from CLI arguments, resolving group names to JIDs."""
    include = _resolve_filter_entries(
        db, args, args.filter_chat_include, args.filter_chat_include_chat
    )
    exclude = _resolve_filter_entries(
        db, args, args.filter_chat_exclude, args.filter_chat_exclude_chat
    )


    if args.filter_chat_include_chat and not include:
        logging.error(
            "No group chat matches the names given with --include-chat. "
            "Check the group names in the chat list of an exported JSON file, "
            "or filter by group identifier with --include instead."
        )
        raise SystemExit(7)

    return (include or None, exclude or None)


def get_chat_condition(
    filter: list[str | tuple[str, bool]] | None,
    include: bool,
    columns: list[str],
    jid: str | None = None,
    platform: str | None = None
) -> str:
    """Generates a SQL condition for filtering chats based on inclusion or exclusion criteria.

    SQL injection risks from chat filters were evaluated during development and deemed negligible
    due to the tool's offline, trusted-input model (user running this tool on WhatsApp
    backups/databases on their own device).

    Args:
        filter: A list of filter entries. Each entry is either a plain string
            (matched against any chat) or a (value, True) tuple, which restricts
            the match to group chats. Group-only entries are skipped when the
            query provides no way to identify groups.
        include: True to include chats that match the filter, False to exclude them.
        columns: A list of column names to check against the filter.
        jid: The JID column name (used for group identification).
        platform: The platform ("android" or "ios") for platform-specific JID queries.

    Returns:
        A SQL condition string.

    Raises:
        ValueError: If the column count is invalid or an unsupported platform is provided.
    """
    if not filter:
        return ""

    if jid is not None and len(columns) < 2:
        raise ValueError(
            "There must be at least two elements in argument columns if jid is not None")

    # Get group condition if needed
    is_group_condition = None
    if jid is not None:
        is_group_condition = _get_group_condition(jid, platform)

    # Build conditions for each chat filter
    conditions = []
    for chat in filter:
        group_only = False
        if isinstance(chat, tuple):
            chat, group_only = chat

        # Add connector for subsequent conditions (with double space)
        connector = " OR" if include else " AND"
        prefix = connector if conditions else ""

        if group_only:
            # The entry matches group chats only: the chat's own JID must
            # match and the chat must be a group.
            if is_group_condition is None:
                logging.debug(
                    "Chat filter value '%s' matches group chats only, but this "
                    "query provides no group context, so the value is skipped.",
                    chat)
                continue
            match_condition = f"({columns[0]} LIKE '%{chat}%' AND {is_group_condition})"
            if include:
                conditions.append(f"{prefix} {match_condition}")
            else:
                conditions.append(f"{prefix} NOT {match_condition}")
            continue

        # Primary column condition
        operator = "LIKE" if include else "NOT LIKE"
        conditions.append(f"{prefix} {columns[0]} {operator} '%{chat}%'")

        # Secondary column condition for groups
        if len(columns) > 1 and is_group_condition:
            if include:
                group_condition = f" OR ({columns[1]} {operator} '%{chat}%' AND {is_group_condition})"
            else:
                # The sender is NULL for private and own messages, which must stay.
                # Not limited to groups: status posts carry a sender as well.
                group_condition = f" AND IFNULL({columns[1]}, '') {operator} '%{chat}%'"
            conditions.append(group_condition)

    if not conditions:
        return ""
    combined_conditions = "".join(conditions)
    return f"AND ({combined_conditions})"


def sanitize_path_join(resolved_base: str, raw_path: str) -> str | None:
    """Sanitizes a path by joining it with a resolved base path and ensuring it's within the base.

    Args:
        resolved_base (str): The normalized, absolute base path (e.g., via os.path.abspath). Trusted data.
        raw_path (str): The raw path to join. Untrusted data.

    Returns:
        str | None: The sanitized path or None if invalid.
    """
    if not raw_path or "\x00" in raw_path:
        return None

    clean = raw_path.replace("\\", "/").lstrip("/")

    # Strip Windows drive letters (e.g., "C:foo" -> "foo"), without misinterpreting "::$DATA"
    if len(clean) >= 2 and clean[1] == ":" and clean[0].isalpha():
        clean = clean[2:].lstrip("/")

    parts = [p for p in clean.split("/") if p not in ("", ".", "..")]

    if parts and parts[0].startswith("~"):
        parts[0] = parts[0].lstrip("~")
        if not parts[0]:
            parts.pop(0)

    if not parts:
        return None

    # Strip Windows Alternate Data Streams (e.g., file.txt::$DATA -> file.txt)
    parts[-1] = parts[-1].split(":")[0]
    if not parts[-1]:
        return None

    # Ensure the destination is within the resolved base directory
    destination = os.path.abspath(os.path.join(resolved_base, *parts))
    base_prefix = resolved_base if resolved_base.endswith(os.sep) else resolved_base + os.sep
    if not destination.startswith(base_prefix):
        return None

    return destination


def _to_html_media_path(path: str | Path, media_folder: str | Path) -> str:
    """Convert a filesystem media path into a browser-safe relative POSIX path."""
    if isinstance(path, Path):
        path = str(path)
    if isinstance(media_folder, Path):
        media_folder = str(media_folder)

    is_windows_path = (
        "\\" in path
        or "\\" in media_folder
        or bool(ntpath.splitdrive(path)[0])
        or bool(ntpath.splitdrive(media_folder)[0])
    )

    path_mod = ntpath if is_windows_path else posixpath
    try:
        rel_path = path_mod.relpath(
            path_mod.normpath(path),
            path_mod.normpath(media_folder),
        )
    except ValueError:
        rel_path = path

    if rel_path == ".":
        return ""
    return rel_path.replace("\\", "/")


# Each device's media folder holds at least one of these subfolders.
MEDIA_FOLDER_MARKERS = {
    Device.ANDROID: (("Media",),),
    Device.IOS: (("Message", "Media"), ("Media", "Profile")),
}
MEDIA_FOLDER_HINTS = {
    Device.ANDROID: 'For Android, --media should be the "WhatsApp" folder that holds "Media".',
    Device.IOS: (
        "For iOS, --media should be the extracted app group folder "
        '(such as "AppDomainGroup-group.net.whatsapp.WhatsApp.shared") that holds '
        '"Message" and "Media", not the "Message/Media" folder inside it.'
    ),
}


def validate_media_folder(media_folder: str, device: Device) -> None:
    """Warn if --media doesn't look like the device's WhatsApp media folder."""
    markers = MEDIA_FOLDER_MARKERS[device]
    if any(os.path.isdir(os.path.join(media_folder, *marker)) for marker in markers):
        return
    absolute = os.path.abspath(media_folder)
    if not os.path.isdir(media_folder):
        logging.warning(f"The media folder does not exist: {absolute}")
    else:
        expected = " or ".join("/".join(marker) for marker in markers)
        logging.warning(f"The media folder {absolute} has no {expected} folder.")
    logging.warning(MEDIA_FOLDER_HINTS[device])


def log_missing_media(missing: int, looked_up: int, media_folder: str) -> None:
    """Warn about media files that the database lists but the media folder lacks."""
    if missing == 0:
        return
    logging.warning(
        f"{missing} of {looked_up} media files were not found in {os.path.abspath(media_folder)}.\n"
        'The output shows them as "The media is missing".'
    )


def normalize_mention_jid(jid: str) -> str | None:
    """Return `<digits>@<suffix>`, dropping any `:device` part."""
    user_part, sep, domain = jid.strip().partition("@")
    if not sep or domain not in _ALLOWED_SUFFIXES:
        return None

    user, colon, device = user_part.partition(":")
    if not (user.isascii() and user.isdigit()):
        return None
    if colon and not (device.isascii() and device.isdigit()):
        return None

    return f"{user}@{domain}"


# Android Specific
CRYPT14_OFFSETS = (
    {"iv": 67, "db": 191},
    {"iv": 67, "db": 190},
    {"iv": 66, "db": 99},
    {"iv": 67, "db": 193},
    {"iv": 67, "db": 194},
    {"iv": 67, "db": 158},
    {"iv": 67, "db": 196},
)

# 1, 25 = image/jpeg, 3, 28 = video/mp4, 13, 62 = video/mp4 (GIF),
# 42, 43 = view-once image/video, 57 = image/jpeg
MEDIA_WITH_CAPTION = {1, 3, 13, 25, 28, 42, 43, 57, 62}


class Crypt(IntEnum):
    CRYPT15 = 15
    CRYPT14 = 14
    CRYPT12 = 12


class DbType(StrEnum):
    MESSAGE = "message"
    CONTACT = "contact"


class FilterType(StrEnum):
    PHONE_NUMBER = "phone number"
    GROUP_NAME = "group name"


@dataclass(frozen=True)
class OptionalSQL:
    selection: str
    join: str


def determine_metadata(content: sqlite3.Row, init_msg: str | None) -> Markup | None:
    """Determines the metadata of a message.

    Args:
        content (sqlite3.Row): A row from the messages table.
        init_msg (str | None): The initial message, if any.

    Returns:
        A Markup object containing the metadata, or None if the type is unsupported.
    """
    msg = escape(init_msg) if init_msg else Markup("")
    if content["is_me_joined"] == 1:  # Override
        return Markup("You were added into the group by ") + msg
    if content["action_type"] == 1:
        msg += Markup(' changed the group name to "') + \
            escape(content['data'] or "") + Markup('"')
    elif content["action_type"] == 4:
        msg += Markup(" was added to the group")
    elif content["action_type"] == 5:
        msg += Markup(" left the group")
    elif content["action_type"] == 6:
        msg += Markup(" changed the group icon")
    elif content["action_type"] == 7:
        msg = Markup("You were removed")
    elif content["action_type"] == 8:
        msg += Markup("WhatsApp Internal Error Occurred: "
                      "you cannot send message to this group")
    elif content["action_type"] == 9:
        msg += Markup(" created a broadcast channel")
    elif content["action_type"] == 10:
        try:
            old = escape(content['old_jid'].split('@')[0])
            new = escape(content['new_jid'].split('@')[0])
        except (AttributeError, IndexError):
            return None
        else:
            msg = old + Markup(" changed their number to ") + new
    elif content["action_type"] == 11:
        msg += Markup(' created a group with name: "') + \
            escape(content['data'] or "") + Markup('"')
    elif content["action_type"] == 12:
        msg += Markup(" added someone")  # TODO: Find out who
    elif content["action_type"] == 13:
        return  # Someone left the group
    elif content["action_type"] == 14:
        msg += Markup(" removed someone")  # TODO: Find out who
    elif content["action_type"] == 15:
        return  # Someone promoted someone as an admin
    elif content["action_type"] == 18:
        if msg != "You":
            msg = Markup("The security code between you and ") + \
                msg + Markup(" changed")
        else:
            msg = Markup("The security code in this chat changed")
    elif content["action_type"] == 19:
        msg = Markup("This chat is now end-to-end encrypted")
    elif content["action_type"] == 20:
        # TODO: Find out who
        msg = Markup("Someone joined this group by using a invite link")
    elif content["action_type"] == 27:
        # Escape the description first, then replace literal newlines with <br>.
        # Any <br> that was already in the description text becomes &lt;br&gt;.
        description = escape(content['data'] or "Unknown").replace(
            "\n", Markup("<br>"))
        msg += Markup(" changed the group description to:<br>") + description
    elif content["action_type"] == 28:
        try:
            old = escape(content['old_jid'].split('@')[0])
            new = escape(content['new_jid'].split('@')[0])
        except (AttributeError, IndexError):
            return None
        else:
            msg = old + Markup(" changed their number to ") + new
    elif content["action_type"] == 46:
        return  # Voice message in PM??? Seems no need to handle.
    elif content["action_type"] == 47:
        msg = Markup("The contact is an official business account")
    elif content["action_type"] == 50:
        msg = Markup(
            "The contact's account type changed from business to standard")
    elif content["action_type"] == 56:
        msg = Markup("Messgae timer was enabled/updated/disabled")
    elif content["action_type"] == 57:
        if msg != "You":
            msg = Markup("The security code between you and ") + \
                msg + Markup(" changed")
        else:
            msg = Markup("The security code in this chat changed")
    elif content["action_type"] == 58:
        msg = Markup("You blocked/unblocked this contact")
    elif content["action_type"] == 67:
        return  # (PM) this contact use secure service from Facebook???
    elif content["action_type"] == 69:
        # (PM) this contact use secure service from Facebook??? What's the difference with 67????
        return
    else:
        return  # Unsupported
    return msg


def get_status_location(output_folder: str, offline_static: str | None) -> str:
    """
    Gets the location of the W3.CSS file, either from web or local storage.

    Args:
        output_folder (str): The folder where offline static files will be stored.
        offline_static (str): The subfolder name for static files. If falsy, returns web URL.

    Returns:
        str: The path or URL to the W3.CSS file.
    """
    w3css = "https://www.w3schools.com/w3css/4/w3.css"
    if not offline_static:
        return w3css
    static_folder = os.path.join(output_folder, offline_static)
    if not os.path.isdir(static_folder):
        os.mkdir(static_folder)
    w3css_path = os.path.join(static_folder, "w3.css")
    if not os.path.isfile(w3css_path):
        content = _download(w3css)
        with open(w3css_path, "wb") as f:
            f.write(content)
    w3css = os.path.join(offline_static, "w3.css")
    return w3css


def get_tailwind_location(
    output_folder: str,
    offline_static: str | None,
    embed_css: bool = False,
) -> str:
    """Gets the Tailwind script URL, local path, or verified inline source."""
    def verify_checksum(content: bytes) -> None:
        checksum = (
            "sha512-"
            + base64.b64encode(hashlib.sha512(content).digest()).decode("ascii")
        )
        if not hmac.compare_digest(checksum, _TAILWIND_SHA512):
            raise ValueError(f"Tailwind CSS checksum mismatch for {_TAILWIND_URL}")

    if not embed_css and not offline_static:
        return _TAILWIND_URL

    if embed_css:
        content = _download(_TAILWIND_URL)
        verify_checksum(content)
        return Markup(f"<script>{content.decode('utf-8')}</script>")

    static_folder = os.path.join(output_folder, offline_static)
    if not os.path.isdir(static_folder):
        os.mkdir(static_folder)
    tailwind_path = os.path.join(static_folder, "tailwindcss.js")
    downloaded = not os.path.isfile(tailwind_path)
    if downloaded:
        content = _download(_TAILWIND_URL)
    else:
        with open(tailwind_path, "rb") as f:
            content = f.read()
    verify_checksum(content)
    if downloaded:
        with open(tailwind_path, "wb") as f:
            f.write(content)
    return os.path.join(offline_static, "tailwindcss.js")


def check_jid_map(db: sqlite3.Connection) -> bool:
    """
    Checks if the jid_map table exists in the database.

    Args:
        db (sqlite3.Connection): The SQLite database connection.

    Returns:
        bool: True if the jid_map table exists, False otherwise.
    """
    cursor = db.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='jid_map'")
    return cursor.fetchone() is not None


def get_lid_map(db, jid_map_exists):
    """Map LID users to their phone number JIDs using the jid_map table."""
    if not jid_map_exists:
        return {}
    query = """
        SELECT lid.user AS lid_user, pn.raw_string AS pn_jid
        FROM jid_map
            INNER JOIN jid lid
                ON jid_map.lid_row_id = lid._id
            INNER JOIN jid pn
                ON jid_map.jid_row_id = pn._id
        WHERE lid.user IS NOT NULL AND pn.raw_string IS NOT NULL
    """
    with closing(db.cursor()) as c:
        c.execute(query)
        return {row["lid_user"]: row["pn_jid"] for row in c.fetchall()}


def get_jid_map_sql(jid_map_exists: bool) -> tuple[OptionalSQL, OptionalSQL]:
    """Return optional SQL selections and joins for chat and sender JIDs."""
    if jid_map_exists:
        join = """LEFT JOIN jid_map as jid_map_global
                    ON chat.jid_row_id = jid_map_global.lid_row_id
                LEFT JOIN jid lid_global
                    ON jid_map_global.jid_row_id = lid_global._id
                LEFT JOIN jid_map as jid_map_group
                    ON message.sender_jid_row_id = jid_map_group.lid_row_id
                LEFT JOIN jid lid_group
                    ON jid_map_group.jid_row_id = lid_group._id"""
        remote_selection = "COALESCE(lid_global.raw_string, jid_global.raw_string)"
        group_selection = "COALESCE(lid_group.raw_string, jid_group.raw_string)"
    else:
        join = ""
        remote_selection = "jid_global.raw_string"
        group_selection = "jid_group.raw_string"
    return (
        OptionalSQL(selection=remote_selection, join=join),
        OptionalSQL(selection=group_selection, join=join),
    )


def get_transcription_selection(db: sqlite3.Connection) -> OptionalSQL:
    """
    Returns the SQL selection statement for transcription text based on the database schema.

    Args:
        db (sqlite3.Connection): The SQLite database connection.
    Returns:
        OptionalSQL: The SQL selection statement for transcription.
    """
    cursor = db.cursor()
    cursor.execute("PRAGMA table_info(message_media)")
    columns = [row[1] for row in cursor.fetchall()]

    if "raw_transcription_text" in columns:
        selection = "message_media.raw_transcription_text AS transcription_text"
    else:
        selection = "NULL AS transcription_text"
    return OptionalSQL(selection=selection, join="")


def get_media_caption_selection(db: sqlite3.Connection) -> OptionalSQL:
    """
    Returns the SQL selection statement for the media caption based on the database schema.

    On the new schema, documents keep their caption in message_media.media_caption.

    Args:
        db (sqlite3.Connection): The SQLite database connection.
    Returns:
        OptionalSQL: The SQL selection statement for the media caption.
    """
    cursor = db.cursor()
    cursor.execute("PRAGMA table_info(message_media)")
    columns = [row[1] for row in cursor.fetchall()]

    if "media_caption" in columns:
        selection = "message_media.media_caption AS media_caption"
    else:
        selection = "NULL AS media_caption"
    return OptionalSQL(selection=selection, join="")


def get_call_log_selection(db: sqlite3.Connection) -> OptionalSQL:
    """
    Returns the SQL selection statement for the call log based on the database schema.

    Args:
        db (sqlite3.Connection): The SQLite database connection.
    Returns:
        OptionalSQL: The SQL selection statement and join clause for the call log.
    """
    cursor = db.cursor()
    cursor.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' "
        "AND name IN ('message_call_log', 'call_log')")

    if cursor.fetchone()[0] == 2:
        # Call entries shown inside a chat (message_type 90) link to call_log
        call_log_selection = """call_log.video_call as call_video_call,
                            call_log.call_result,
                            call_log.duration as call_duration,
                            call_log.bytes_transferred as call_bytes_transferred,"""
        call_log_join = """LEFT JOIN message_call_log
                            ON message_call_log.message_row_id = message._id
                        LEFT JOIN call_log
                            ON call_log._id = message_call_log.call_log_row_id"""
    else:
        call_log_selection = """NULL as call_video_call,
                            NULL as call_result,
                            NULL as call_duration,
                            NULL as call_bytes_transferred,"""
        call_log_join = ""
    return OptionalSQL(selection=call_log_selection, join=call_log_join)


def get_message_mentions_selection(jid_map_exists: bool) -> OptionalSQL:
    """Returns the SQL selection and join for message mention JID mappings."""
    if jid_map_exists:
        selection = "pn.raw_string AS pn_jid"
        join = """LEFT JOIN jid_map
                ON jid_map.lid_row_id = j._id
           LEFT JOIN jid pn
                ON pn._id = jid_map.jid_row_id"""
    else:
        selection = "NULL AS pn_jid"
        join = ""
    return OptionalSQL(selection=selection, join=join)


_URLIZE_CACHE_SIZE = 1024
_URLIZE_CACHE_MAX_LEN = 256


@lru_cache(maxsize=_URLIZE_CACHE_SIZE)
def _urlize_cached(
    value: str,
    is_markup: bool,
    trim_url_limit: int | None,
    rel: str | None,
    target: str | None,
) -> str:
    text = Markup(value) if is_markup else value
    return jinja2.utils.urlize(
        text,
        trim_url_limit=trim_url_limit,
        rel=rel,
        target=target,
    )


@jinja2.pass_eval_context
def cached_urlize(
    eval_ctx: jinja2.nodes.EvalContext,
    value: Any,
    trim_url_limit: int | None = None,
    nofollow: bool = False,
    target: str | None = None,
    rel: str | None = None,
    extra_schemes: Any = None,
) -> str | Markup:
    """Drop-in replacement for Jinja2's urlize filter with candidate gating and bounded caching."""
    value_type = type(value)
    if value_type is not str and value_type is not Markup:
        return jinja2.filters.do_urlize(
            eval_ctx,
            value,
            trim_url_limit=trim_url_limit,
            nofollow=nofollow,
            target=target,
            rel=rel,
            extra_schemes=extra_schemes,
        )

    policies = eval_ctx.environment.policies
    if extra_schemes is None:
        extra_schemes = policies["urlize.extra_schemes"] or ()
    else:
        extra_schemes = tuple(extra_schemes)

    if extra_schemes:
        return jinja2.filters.do_urlize(
            eval_ctx,
            value,
            trim_url_limit=trim_url_limit,
            nofollow=nofollow,
            target=target,
            rel=rel,
            extra_schemes=extra_schemes,
        )

    is_markup = value_type is Markup
    # Fast-path: Jinja2's default urlize rules can only linkify strings
    # containing '.', '@' (email/mailto), or '://' (scheme without dot, e.g. http://localhost).
    if "." not in value and "@" not in value and "://" not in value:
        if is_markup:
            return value if eval_ctx.autoescape else str(value)
        escaped = escape(value)
        return escaped if eval_ctx.autoescape else str(escaped)

    rel_parts = set((rel or "").split())
    if nofollow:
        rel_parts.add("nofollow")
    rel_parts.update((policies["urlize.rel"] or "").split())
    resolved_rel = " ".join(sorted(rel_parts)) or None

    if target is None:
        target = policies["urlize.target"]

    if len(value) <= _URLIZE_CACHE_MAX_LEN:
        rv = _urlize_cached(
            str(value),
            is_markup,
            trim_url_limit,
            resolved_rel,
            target,
        )
    else:
        rv = jinja2.utils.urlize(
            value,
            trim_url_limit=trim_url_limit,
            rel=resolved_rel,
            target=target,
        )

    return Markup(rv) if eval_ctx.autoescape else rv


def setup_template(template: str | None, no_avatar: bool, experimental: bool = False) -> jinja2.Template:
    """
    Sets up the Jinja2 template environment and loads the template.

    Args:
        template (str | None): Path to custom template file. If None, uses default template.
        no_avatar (bool): Whether to disable avatar display in the template.
        experimental (bool, optional): Whether to use experimental template features. Defaults to False.

    Returns:
        jinja2.Template: The configured Jinja2 template object.
    """
    if template is None or experimental:
        template_dir = os.path.dirname(__file__)
        template_file = "whatsapp.html" if not experimental else template
    else:
        template_dir = os.path.dirname(template)
        template_file = os.path.basename(template)
    template_loader = jinja2.FileSystemLoader(searchpath=template_dir)
    template_env = jinja2.Environment(
        loader=template_loader,
        autoescape=True,
        auto_reload=False,
    )
    template_env.globals.update(
        determine_day=determine_day,
        no_avatar=no_avatar
    )
    template_env.filters['sanitize_except'] = sanitize_except
    template_env.filters['bytes_to_readable'] = bytes_to_readable
    template_env.filters['urlize'] = cached_urlize
    return template_env.get_template(template_file)


# iOS Specific
APPLE_TIME = 978307200
WHATSAPP_PREFS_FILES = (
    "group.net.whatsapp.WhatsApp.shared.plist",
    "group.net.whatsapp.WhatsAppSMB.shared.plist",
)


@dataclass
class OwnIdentity:
    own_users: set[str]
    own_name: str

    def __post_init__(self) -> None:
        self.own_users = set(self.own_users or ())
        self.own_name = self.own_name or "You"


@dataclass(frozen=True)
class ZMetadata:
    quoted_id: str | None = None
    mentioned_jids: tuple[str, ...] = ()



def _jid_user(jid):
    return jid.split("@", 1)[0].split(":", 1)[0]


def read_plist_dict(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        with path.open("rb") as f:
            prefs = BPListReader(f.read()).parse()
    except Exception:
        return None
    return prefs if isinstance(prefs, dict) else None


def _infer_own_users_from_db(db) -> set[str]:
    c = db.cursor()
    c.execute(
        "SELECT DISTINCT ZTOJID FROM ZWAMESSAGE "
        "WHERE ZISFROMME = 0 AND ZTOJID IS NOT NULL"
    )
    return {
        _jid_user(jid)
        for (jid,) in c.fetchall()
        if isinstance(jid, str) and jid.endswith(("@s.whatsapp.net", "@lid"))
    }


def _extract_identity(prefs: dict) -> OwnIdentity:
    def _as_str(value: object) -> str | None:
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="ignore")
        return value if isinstance(value, str) else None

    own_users = {
        _jid_user(value)
        for key in ("OwnJabberID", "lid")
        if (value := _as_str(prefs.get(key)))
    }
    name = _as_str(prefs.get("FullUserName")) or "You"
    return OwnIdentity(own_users, name)


def _load_own_identity(media_folder: str | Path) -> OwnIdentity:
    prefs_dir = Path(media_folder) / "Library" / "Preferences"
    for filename in WHATSAPP_PREFS_FILES:
        prefs = read_plist_dict(prefs_dir / filename)
        if prefs is not None:
            return _extract_identity(prefs)
    return OwnIdentity(set(), "You")


def safe_name(text: str | bytes) -> str:
    """
    Sanitize the input text and generates a safe file name.
    This function serves a similar purpose to slugify() from
    Django previously used in this project, but is a clean-room
    Reimplementation tailored for performance and a narrower
    Use case for this project. Licensed under the same terms
    As the project (MIT).

    Args:
        text (str | bytes): The string to be sanitized.

    Returns:
        str: The sanitized string with only alphanumerics, underscores, or hyphens.
    """
    if isinstance(text, bytes):
        text = text.decode("utf-8", "ignore")
    elif not isinstance(text, str):
        raise TypeError("value must be a string or bytes")
    normalized_text = unicodedata.normalize("NFKC", text)
    safe_chars = [char for char in normalized_text if char.isalnum()
                  or char in "-_ ."]
    return "-".join(''.join(safe_chars).split())


def get_from_string(msg: dict, chat_id: str) -> str:
    """Return the number or name for the sender"""
    if msg["from_me"]:
        return "Me"
    if msg["sender"]:
        return str(msg["sender"])
    return str(chat_id)


def get_chat_type(chat_id: str) -> str:
    """Return the chat type based on the whatsapp id"""
    if chat_id == "000000000000000":
        return "calls"
    elif chat_id.endswith("@s.whatsapp.net"):
        return "personal_chat"
    elif chat_id.endswith("@g.us"):
        return "private_group"
    elif chat_id == "status@broadcast":
        return "status_broadcast"
    elif chat_id.endswith("@broadcast"):
        return "broadcast_channel"
    logging.warning(
        f"Unknown chat type for {chat_id}, defaulting to private_group")
    return "private_group"


def get_from_id(msg: dict, chat_id: str) -> str:
    """Return the user id for the sender"""
    if msg["from_me"]:
        return "user00000"
    if msg["sender"]:
        return "user" + msg["sender"]
    return f"user{chat_id}"


def get_reply_id(data: dict, reply_key: int) -> int | None:
    """Get the id of the message corresponding to the reply"""
    if not reply_key:
        return None
    for msg_id, msg in data["messages"].items():
        if msg["key_id"] == reply_key:
            return msg_id
    return None


def telegram_json_format(jik: str, data: dict, timezone_offset) -> dict:
    """Convert the data to the Telegram export format"""
    timing = Timing(timezone_offset or None)
    try:
        chat_id = int(''.join([c for c in jik if c.isdigit()]))
    except ValueError:
        # not a real chat: e.g. statusbroadcast
        chat_id = 0
    json_obj = {
        "name": data["name"] if data["name"] else jik,
        "type": get_chat_type(jik),
        "id": chat_id,
        "messages": [{
            "id": int(msgId),
            "type": "message",
            "date": timing.format_timestamp(msg["timestamp"], "%Y-%m-%dT%H:%M:%S") or "1970-01-01T00:00:00",
            "date_unixtime": int(msg["timestamp"]),
            "from": get_from_string(msg, chat_id),
            "from_id": get_from_id(msg, chat_id),
            "reply_to_message_id": get_reply_id(data, msg["reply"]),
            "text": msg["data"],
            "text_entities": [
                {
                    # TODO this will lose formatting and different types
                    "type": "plain",
                    "text": msg["data"],
                }
            ],
        }
            for msgId, msg in data["messages"].items()]
    }
    # remove empty messages and replies
    for msg_id, msg in enumerate(json_obj["messages"]):
        if not msg["reply_to_message_id"]:
            del json_obj["messages"][msg_id]["reply_to_message_id"]
    json_obj["messages"] = [m for m in json_obj["messages"] if m["text"]]
    return json_obj


# The characters a phone number label needs: digits, the plus sign for
# country codes and the hyphen as a digit group separator.
_PHONE_NUMBER_CHARS = set("+-0123456789")

# Decorative separators that iOS may add when formatting a phone number
# label but that carry no meaning (spaces, parentheses, dots, slashes).
_PHONE_DECORATION_CHARS = set(" ()./")

# The characters a label may consist of to be considered phone-like.
# Labels containing anything else (e.g. contact names) are left untouched.
_PHONE_LABEL_CHARS = _PHONE_NUMBER_CHARS | _PHONE_DECORATION_CHARS


def _is_phone_dash(char):
    """Check whether a character is a dash (Unicode category "Pd")."""
    return unicodedata.category(char) == "Pd"


@lru_cache(maxsize=2048)
def normalize_phone_label(label):
    """Reduce a phone-number label to a bare phone number.

    The same contact may be labeled differently across backups: iOS
    sometimes wraps phone-number labels in Unicode bidi/isolating control
    characters and formats them with Unicode spaces and dashes (e.g.
    "\u202a+1\u00a0(202)\u00a0555\u20110123\u202c" for "+1 (202) 555-0123"),
    which breaks exact sender matching even though the WhatsApp ID is
    unchanged. A label that consists only of phone-number characters is
    therefore reduced to what a phone number actually needs (digits, "+"
    and "-"): Unicode compatibility variants are folded to their ASCII
    counterparts, invisible control characters are dropped and decorative
    separators are removed. Labels that are not phone-like (e.g. contact
    names) and empty labels are returned unchanged.

    Args:
        label (str | None): The label to normalize.

    Returns:
        str | None: The bare phone number, or the original label if it
        is empty or not phone-like.
    """
    if not label:
        return label

    # Fold Unicode compatibility variants to their ASCII counterparts
    # (e.g. "\u00a0" -> " ", fullwidth digits -> digits). Note that dash
    # variants such as "\u2011" only fold to another dash ("\u2010"), so
    # they are folded through their Unicode category ("Pd") below.
    normalized = unicodedata.normalize("NFKC", label)

    # Drop invisible control characters (e.g. bidi markers): a phone
    # number label is carried by its visible characters alone.
    visible = [char for char in normalized if char.isprintable()]

    # Only a label made up entirely of phone-number characters is
    # normalized; anything else (e.g. a contact name) is preserved.
    is_phone_like = (
        any(char.isdigit() for char in visible)
        and all(
            char in _PHONE_LABEL_CHARS or _is_phone_dash(char)
            for char in visible
        )
    )
    if not is_phone_like:
        return label

    # Keep only the characters a phone number actually needs: dashes
    # become the ASCII hyphen, the decorative separators are dropped.
    return "".join(
        "-" if _is_phone_dash(char) else char
        for char in visible
        if char in _PHONE_NUMBER_CHARS or _is_phone_dash(char)
    )


class WhatsAppIdentifier(StrEnum):
    # AppDomainGroup-group.net.whatsapp.WhatsApp.shared-ChatStorage.sqlite
    MESSAGE = "7c7fba66680ef796b916b067077cc246adacf01d"
    # AppDomainGroup-group.net.whatsapp.WhatsApp.shared-ContactsV2.sqlite
    CONTACT = "b8548dc30aa1030df0ce18ef08b882cf7ab5212f"
    # AppDomainGroup-group.net.whatsapp.WhatsApp.shared-CallHistory.sqlite
    CALL = "1b432994e958845fffe8e2f190f26d1511534088"
    DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"


class WhatsAppBusinessIdentifier(StrEnum):
    # AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared-ChatStorage.sqlite
    MESSAGE = "724bd3b98b18518b455a87c1f3ac3a0d189c4466"
    # AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared-ContactsV2.sqlite
    CONTACT = "d7246a707f51ddf8b17ee2dddabd9e0a4da5c552"
    # AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared-CallHistory.sqlite
    CALL = "b463f7c4365eefc5a8723930d97928d4e907c603"
    DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared"


class JidType(IntEnum):
    PM = 0
    GROUP = 1
    SYSTEM_BROADCAST = 5
    STATUS = 11
