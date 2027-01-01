#!/usr/bin/python3

import base64
import json
import os
import logging
import shutil
import re
from glob import glob
from tqdm import tqdm
from pathlib import Path
from mimetypes import MimeTypes
from markupsafe import Markup, escape
from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import _EMPTY_ZMETADATA, APPLE_TIME, OwnIdentity, get_chat_condition, Device, normalize_phone_label
from Whatsapp_Chat_Exporter.utility import bytes_to_readable, convert_time_unit, safe_name, _to_html_media_path
from Whatsapp_Chat_Exporter.utility import log_missing_media, normalize_mention_jid
from Whatsapp_Chat_Exporter.protobuf_decoder import decode_poll_from_receipt_blob, decode_protobuf_fields, parse_zmetadata
from Whatsapp_Chat_Exporter.media_timestamp import process_media_with_timestamp


_MENTION_RE = re.compile(r"@(\d+)\b(?![.-]\w)", re.ASCII)


def _resolve_digits(digits, data, own_identity: OwnIdentity):
    """Resolve a numeric mention as a LID or phone-number contact."""
    for jid in (f"{digits}@lid", f"{digits}@s.whatsapp.net"):
        chat = data.get_chat(jid)
        if chat is not None and chat.name:
            return "@" + chat.name
    if digits in own_identity.own_users:
        return "@" + own_identity.own_name
    return "@" + digits


def _resolve_mentions(
    text,
    data,
    own_identity: OwnIdentity | None = None,
    mentioned_jids: tuple[str, ...] | None = None,
):
    """Resolve @<digits> mentions via metadata JIDs, then legacy LID/phone lookups."""
    if own_identity is not None and not isinstance(own_identity, OwnIdentity):
        raise ValueError("own_identity must be an OwnIdentity or None")

    if data is None or not isinstance(text, str) or "@" not in text:
        return text

    identity = own_identity or OwnIdentity(set(), "You")

    if not mentioned_jids:
        return _MENTION_RE.sub(
            lambda m: _resolve_digits(m.group(1), data=data, own_identity=identity),
            text,
        )

    metadata_jids_by_user: dict[str, list[str]] = {}
    for jid in mentioned_jids:
        if not isinstance(jid, str):
            continue
        canonical = normalize_mention_jid(jid)
        if canonical is not None:
            user = canonical.split("@", 1)[0]
            metadata_jids_by_user.setdefault(user, []).append(canonical)

    def _resolve_match(match: re.Match[str]) -> str:
        digits = match.group(1)
        for jid in metadata_jids_by_user.get(digits, ()):
            chat = data.get_chat(jid)
            if chat is not None and chat.name:
                return "@" + chat.name
        return _resolve_digits(digits, data=data, own_identity=identity)

    return _MENTION_RE.sub(_resolve_match, text)


def contacts(db, data):
    """Process WhatsApp contacts with name and status information."""
    c = db.cursor()
    c.execute("""SELECT count() FROM ZWAADDRESSBOOKCONTACT""")
    total_row_number = c.fetchone()[0]
    logging.info(
        f"Pre-processing contacts...({total_row_number})", extra={"clear": True})

    # Check if expected columns exist before querying,
    # to handle different WhatsApp versions (mainly ZLID).
    c.execute("PRAGMA table_info(ZWAADDRESSBOOKCONTACT)")
    column_names = [info[1] for info in c.fetchall()]
    all_cols = ["ZWHATSAPPID", "ZLID", "ZFULLNAME", "ZABOUTTEXT"]
    columns = [col for col in all_cols if col in column_names]

    c.execute(f"""SELECT {', '.join(columns)} FROM ZWAADDRESSBOOKCONTACT""")
    with tqdm(total=total_row_number, desc="Processing contacts", unit="contact", leave=False) as pbar:
        for content in c:
            zwhatsapp_id = content["ZWHATSAPPID"]
            if zwhatsapp_id is None:
                pbar.update(1)
                continue
            if not zwhatsapp_id.endswith("@s.whatsapp.net"):
                zwhatsapp_id += "@s.whatsapp.net"

            lid = content["ZLID"] if "ZLID" in columns and content["ZLID"] else None

            # The address book can hold several rows for one WhatsApp ID, e.g. the
            # same number saved under more than one name. Enrich the chat that is
            # already there instead of adding a second one for the same ID.
            if zwhatsapp_id in data:
                existing_chat = data.get_chat(zwhatsapp_id)
                existing_chat.name = existing_chat.name or content["ZFULLNAME"]
                existing_chat.status = existing_chat.status or content["ZABOUTTEXT"]

                if lid and lid not in existing_chat.aliases:
                    data.add_alias(lid, zwhatsapp_id)
                    existing_chat.aliases.append(lid)

                pbar.update(1)
                continue

            current_chat = ChatStore(Device.IOS)
            if content["ZFULLNAME"]:
                current_chat.name = content["ZFULLNAME"]
            if content["ZABOUTTEXT"]:
                current_chat.status = content["ZABOUTTEXT"]
            # Index by WhatsApp ID, with LID as alias if available
            data.add_chat(zwhatsapp_id, current_chat, lid)

            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Pre-processed {total_row_number} contacts in {convert_time_unit(total_time)}")


def process_contact_avatars(current_chat, media_folder, contact_id):
    """Process and assign avatar images for a contact."""
    path = f'{media_folder}/Media/Profile/{contact_id.split("@")[0]}'
    avatars = glob(f"{path}*")

    if 0 < len(avatars) <= 1:
        current_chat.their_avatar = _to_html_media_path(avatars[0], media_folder)
    else:
        for avatar in avatars:
            if avatar.endswith(".thumb") and current_chat.their_avatar_thumb is None:
                current_chat.their_avatar_thumb = _to_html_media_path(avatar, media_folder)
            elif avatar.endswith(".jpg") and current_chat.their_avatar is None:
                current_chat.their_avatar = _to_html_media_path(avatar, media_folder)


def get_contact_name(content):
    """Determine the appropriate contact name based on push name and partner name."""
    is_phone = content["ZPARTNERNAME"].replace(
        "+", "").replace(" ", "").isdigit()
    if content["ZPUSHNAME"] is None or (content["ZPUSHNAME"] and not is_phone):
        return content["ZPARTNERNAME"]
    else:
        return content["ZPUSHNAME"]


def messages(db, data, media_folder, timezone_offset, filter_date, filter_chat, filter_empty):
    """Process WhatsApp messages and contacts from the database."""
    c = db.cursor()
    cursor2 = db.cursor()

    # Build the chat filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    date_filter = f'AND ZMESSAGEDATE {filter_date}' if filter_date is not None else ''

    # Get distinct contacts
    contacts_query = f"""
        SELECT ZCONTACTJID,
            ZPARTNERNAME,
            ZWAPROFILEPUSHNAME.ZPUSHNAME
        FROM ZWACHATSESSION
            INNER JOIN ZWAMESSAGE
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAPROFILEPUSHNAME
                ON ZWACHATSESSION.ZCONTACTJID = ZWAPROFILEPUSHNAME.ZJID
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE 1=1
            {chat_filter_include}
            {chat_filter_exclude}
        GROUP BY ZCONTACTJID;
    """
    c.execute(contacts_query)
    contacts = c.fetchall()
    total_row_number = len(contacts)

    # Process each contact
    with tqdm(total=total_row_number, desc="Processing contacts", unit="contact", leave=False) as pbar:
        for content in contacts:
            contact_name = get_contact_name(content)
            contact_id = content["ZCONTACTJID"]

            # Add or update chat
            if contact_id not in data:
                current_chat = data.add_chat(contact_id, ChatStore(
                    Device.IOS, contact_name, media_folder))
            else:
                current_chat = data.get_chat(contact_id)
                # Only overwrite name if we have a better one (not a phone number)
                # or if there's no existing name
                if current_chat.name is None or contact_name is not None:
                    is_phone = contact_name.replace(
                        "+", "").replace(" ", "").isdigit() if contact_name else True
                    if not is_phone or current_chat.name is None:
                        current_chat.name = contact_name
                current_chat.my_avatar = "Media/Profile/Photo.jpg"

            # Process avatar images
            process_contact_avatars(current_chat, media_folder, contact_id)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} contacts in {convert_time_unit(total_time)}")

    # Pre-load push names for JIDs not yet in data (especially @lid group members)
    c.execute(
        """SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZPUSHNAME IS NOT NULL""")
    for row in c:
        jid = row["ZJID"]
        if jid not in data:
            push_chat = ChatStore(Device.IOS)
            push_chat.name = row["ZPUSHNAME"]
            data.add_chat(jid, push_chat)
        elif data.get_chat(jid).name is None:
            data.get_chat(jid).name = row["ZPUSHNAME"]

    # Get message count
    message_count_query = f"""
        SELECT count()
        FROM ZWAMESSAGE
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE 1=1
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
    """
    c.execute(message_count_query)
    total_row_number = c.fetchone()[0]
    logging.info(
        f"Processing messages...(0/{total_row_number})", extra={"clear": True})

    # Fetch messages
    messages_query = f"""
        SELECT ZCONTACTJID,
            ZWAMESSAGE.Z_PK,
            ZISFROMME,
            ZMESSAGEDATE,
            ZTEXT,
            ZMESSAGETYPE,
            ZGROUPEVENTTYPE,
            ZWAGROUPMEMBER.ZMEMBERJID,
            ZWAMEDIAITEM.ZMETADATA,
            ZSTANZAID,
            ZGROUPINFO,
            ZSENTDATE,
            ZWAMESSAGE.ZPUSHNAME
        FROM ZWAMESSAGE
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
            LEFT JOIN ZWAMEDIAITEM
                ON ZWAMESSAGE.Z_PK = ZWAMEDIAITEM.ZMESSAGE
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
        WHERE 1=1   
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
        ORDER BY ZMESSAGEDATE ASC;
    """
    c.execute(messages_query)

    # Get quoted replies mapping
    reply_query = """
        SELECT ZWAMESSAGE.ZSTANZAID,
               ZWAMESSAGE.ZTEXT,
               ZWAMEDIAITEM.ZTITLE,
               ZWAMESSAGE.ZMESSAGETYPE,
               ZWAMEDIAITEM.ZMETADATA
        FROM ZWAMESSAGE
        LEFT JOIN ZWAMEDIAITEM
            ON ZWAMESSAGE.Z_PK = ZWAMEDIAITEM.ZMESSAGE
        WHERE ZWAMESSAGE.ZSTANZAID IS NOT NULL
          AND (
              (ZWAMESSAGE.ZTEXT IS NOT NULL AND ZWAMESSAGE.ZTEXT != '')
              OR (ZWAMEDIAITEM.ZTITLE IS NOT NULL AND ZWAMEDIAITEM.ZTITLE != '')
          );
    """
    cursor2.execute(reply_query)

    BATCH_SIZE = 4096

    # Maps lookup_key -> (canonical_stanza_id, quoted_text, mentioned_jids)
    message_map = {}

    while batch := cursor2.fetchmany(BATCH_SIZE):
        for stanza_id, text, title, msg_type, metadata in batch:
            # If deleted (type 14) or empty text, set text to None so it falls back to "Message deleted"
            clean_text = text.strip() if (msg_type != 14 and text and text.strip()) else None
            parent_mentions = parse_zmetadata(metadata).mentioned_jids if metadata else ()
            entry = (stanza_id, clean_text, parent_mentions)

            # Map primary stanza_id
            message_map[stanza_id] = entry

            # Map secondary ZTITLE reference to the exact same canonical stanza_id and text
            if title and title != stanza_id:
                message_map[title] = entry

    own_identity = data.get_system("own_identity")

    # Process each message
    with tqdm(total=total_row_number, desc="Processing messages", unit="msg", leave=False) as pbar:
        while batch := c.fetchmany(BATCH_SIZE):
            for content in batch:
                contact_id = content["ZCONTACTJID"]
                message_pk = content["Z_PK"]
                is_group_message = content["ZGROUPINFO"] is not None

                # Ensure chat exists
                if contact_id not in data:
                    current_chat = data.add_chat(contact_id, ChatStore(Device.IOS))
                    process_contact_avatars(current_chat, media_folder, contact_id)
                else:
                    current_chat = data.get_chat(contact_id)

                # Create message object
                ts = _message_timestamp(content["ZMESSAGEDATE"])
                message = Message(
                    from_me=content["ZISFROMME"],
                    timestamp=ts,
                    time=ts,
                    key_id=content["ZSTANZAID"],
                    timezone_offset=timezone_offset,
                    message_type=content["ZMESSAGETYPE"],
                    received_timestamp=_received_timestamp(content["ZSENTDATE"]),
                    read_timestamp=None  # TODO: Add timestamp
                )

                # Process message data
                invalid = process_message_data(
                    message,
                    content,
                    is_group_message,
                    data,
                    message_map,
                    own_identity=own_identity
                )
                message.edited = _is_edited(content["ZMESSAGETYPE"], content["ZPUSHNAME"])

                # Add valid messages to chat
                if not invalid:
                    current_chat.add_message(message_pk, message)

            pbar.update(len(batch))
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} messages in {convert_time_unit(total_time)}")


def _message_timestamp(message_date):
    """Convert ZMESSAGEDATE (seconds since the Apple epoch) to a Unix timestamp.

    Rows with a placeholder date before the Unix epoch are clamped to 0:
    unlike _received_timestamp the timestamp is required, so the row stays
    in the export and renders as 1970-01-01 00:00.
    """
    if message_date is None:
        return 0
    timestamp = APPLE_TIME + message_date
    return timestamp if timestamp > 0 else 0


def _received_timestamp(sent_date):
    """Convert ZSENTDATE (seconds since the Apple epoch) to a Unix timestamp.

    Returns None when the date is missing or not after the Unix epoch. Some rows
    store a placeholder such as -978307200, which is 0 in Unix time.
    """
    if not sent_date:
        return None
    timestamp = APPLE_TIME + sent_date
    return timestamp if timestamp > 0 else None


def _is_edited(message_type, encoded_info):
    """Check whether a text message was edited.

    For messages, ZPUSHNAME holds base64-encoded protobuf rather than a name.
    Field 7 marks edited text messages in the backups examined.
    """
    if message_type != 0 or not encoded_info:
        return False
    try:
        fields = decode_protobuf_fields(base64.b64decode(encoded_info, validate=True))
    except ValueError:
        return False
    return any(field == 7 and wire_type == 'bytes' for field, wire_type, _ in fields)


def _member_label(jid, data):
    """Return a display label for a group member JID."""
    name = data.get_chat(jid).name if jid in data else None
    return normalize_phone_label(name or jid.split('@')[0])


def _members_added_text(ztext, data):
    """Format a members-added event whose text is "actor;member,member"."""
    actor, separator, members = ztext.partition(";")
    if not separator or not members:
        return None
    names = [_member_label(jid, data) for jid in members.split(",")]
    added = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"{_member_label(actor, data)} added {added}"


def _system_message_text(content, sender, is_group_message, data):
    """Return the text of a known system message stored without text, or None.
    event (75, 2), (59, 5) are known to exists but we do not know what they are
    """
    message_type = content["ZMESSAGETYPE"]
    event = (message_type, content["ZGROUPEVENTTYPE"])

    # These group events store member IDs in ZTEXT rather than readable text
    if ztext := content["ZTEXT"]:
        if not is_group_message:
            return None
        match event:
            case (6, 50):
                return _members_added_text(ztext, data)
            case (6, 9):
                return f"{sender or 'A participant'} changed their phone number"
            case (6, 2) if ztext.endswith(("@lid", "@s.whatsapp.net")):
                return f"{_member_label(ztext, data)} was added"
            case _:
                return None

    if is_group_message:
        who = sender or "A participant"
        if event == (60, 2):
            return "You sent message history" if content["ZISFROMME"] == 1 else f"{who} sent you message history"
        return {
            (10, 58): f"{who} pinned a message",
            (10, 2): "Messages and calls are end-to-end encrypted",
            (10, 3): f"Your security code with {who} changed",
            (10, 36): f"Your security code with {who} changed",
            (6, 2): f"{who} was added",
            (6, 3): f"{who} left",
            (6, 12): f"{who} created this group",
            (6, 78): "Anyone in this group can invite new members using a group link",
            (6, 15): f"{who} joined using a group link",
            (6, 30): f"Message history was shared with {who}",
        }.get(event)

    if event in ((10, 3), (10, 36)):
        return f"Your security code with {_member_label(content['ZCONTACTJID'], data)} changed"
    return {
        (10, 1): "Missed voice call",
        (10, 2): "Messages and calls are end-to-end encrypted",
        (10, 38): "This business changed how it manages this chat",
        (12, 0): "Waiting for this message",
        (59, 0): "Voice or video call",
    }.get(event)


def process_message_data(message, content, is_group_message, data, message_map, *, own_identity=None):
    """Process and set message data from content row."""
    message_type = content["ZMESSAGETYPE"]

    # Handle group sender info
    if is_group_message and content["ZISFROMME"] == 0:
        name = None
        member_jid = content["ZMEMBERJID"]
        if member_jid is not None:
            if member_jid in data:
                name = data.get_chat(member_jid).name
            if "@" in member_jid:
                fallback = member_jid.split('@')[0]
            else:
                fallback = None
        else:
            fallback = None
        message.sender = normalize_phone_label(name or fallback)
    else:
        message.sender = None

    # Handle system messages that are stored WITHOUT text
    if message_type in {6, 10, 12, 59, 60}:
        system_text = _system_message_text(content, message.sender, is_group_message, data)
        if system_text is not None:
            message.data = system_text
            message.meta = True
            return False

    # Handle system messages that are stored WITH text
    if message_type == 6:
        return process_metadata_message(message, content, is_group_message, data)

    raw_metadata = content["ZMETADATA"]
    parsed_metadata = parse_zmetadata(raw_metadata) if raw_metadata else _EMPTY_ZMETADATA

    # Handle quoted replies
    if raw_key := parsed_metadata.quoted_id:
        lookup = message_map.get(raw_key)
        resolved_stanza, quoted_text, parent_mentions = raw_key, None, ()

        match lookup:
            case tuple((resolved_stanza, quoted_text, parent_mentions, *_)):
                pass
            case tuple((resolved_stanza, quoted_text)):
                pass
            case tuple():
                pass
            case _:
                quoted_text = lookup

        message.reply = resolved_stanza
        message.quoted_data = (
            _resolve_mentions(quoted_text, data, own_identity, parent_mentions)
            if quoted_text
            else "Message deleted"
        )

    # Skip poll vote update messages (type 66)
    if message_type == 66:
        return True  # Invalid, skip

    # Handle poll messages (type 46) - will be enriched by polls() later
    if message_type == 46:
        message.data = "\U0001f4ca Poll"
        return False  # Valid, populated later by polls()

    # Handle stickers
    if message_type == 15:
        message.sticker = True

    # Process message text
    process_message_text(message, content)
    message.data = _resolve_mentions(
        message.data, data, own_identity, parsed_metadata.mentioned_jids
    )

    return False  # Message is valid


def _parse_group_action(ztext, data):
    if ztext.endswith("@lid") or ztext.endswith("@s.whatsapp.net"):
        # This is likely a group member change action
        # Not really sure actually
        name = None
        if ztext in data:
            name = data.get_chat(ztext).name
        if "@" in ztext:
            fallback = ztext.split('@')[0]
        else:
            fallback = None
        entity = name or fallback

        return f"{entity} joined the group"

    elif ztext.startswith("{") and ztext.endswith("}"):
        try:
            metadata = json.loads(ztext)
        except json.JSONDecodeError:
            return ztext  # Not a JSON string, return as-is
        entity = metadata.get('author') or 'Someone'
        if entity != "Someone":
            name = None
            if entity in data:
                name = data.get_chat(entity).name
            if "@" in entity:
                fallback = entity.split('@')[0]
            else:
                fallback = None
            entity = name or fallback
        return f"{entity} changed the group name to {metadata.get('subject', 'Unknown')}."
    elif ztext == "admin_add":
        return f"The administrator has restricted participant additions to admins only."
    else:
        return "Unsupported WhatsApp internal message."


def process_metadata_message(message, content, is_group_message, data):
    """Process metadata messages (action_type 6)."""
    if is_group_message:
        # Group
        if content["ZTEXT"] is not None:
            message.data = _parse_group_action(content["ZTEXT"], data)
            message.meta = True
            return False
        else:
            message.data = None
            return False
    else:
        message.data = None
        return False


def process_message_text(message, content):
    """Process and format message text content."""
    if content["ZISFROMME"] == 1:
        if content["ZMESSAGETYPE"] == 14:
            msg = "Message deleted"
            message.meta = True
        else:
            msg = content["ZTEXT"]
            if msg is not None:
                msg = msg.replace("\r\n", "<br>").replace("\n", "<br>")
    else:
        if content["ZMESSAGETYPE"] == 14:
            msg = "Message deleted"
            message.meta = True
        else:
            msg = content["ZTEXT"]
            if msg is not None:
                msg = msg.replace("\r\n", "<br>").replace("\n", "<br>")

    message.data = msg


def media(db, data, media_folder, filter_date, filter_chat, filter_empty, separate_media=False, fix_dot_files=False,
          embed_exif=False, rename_media=False, timing=None):
    """Process media files from WhatsApp messages."""
    c = db.cursor()

    # Build filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    date_filter = f'AND ZMESSAGEDATE {filter_date}' if filter_date is not None else ''

    # Get media count, with the same conditions as the media query below
    media_count_query = f"""
        SELECT count()
        FROM ZWAMEDIAITEM
            INNER JOIN ZWAMESSAGE
                ON ZWAMEDIAITEM.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE ZMEDIALOCALPATH IS NOT NULL
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
    """
    c.execute(media_count_query)
    total_row_number = c.fetchone()[0]
    logging.info(
        f"Processing media...(0/{total_row_number})", extra={"clear": True})

    # Fetch media items
    media_query = f"""
        SELECT ZCONTACTJID,
            ZMESSAGE,
            ZMEDIALOCALPATH,
            ZMEDIAURL,
            ZVCARDSTRING,
            ZMEDIAKEY,
            ZTITLE,
            ZWAMEDIAITEM.ZMETADATA
        FROM ZWAMEDIAITEM
            INNER JOIN ZWAMESSAGE
                ON ZWAMEDIAITEM.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE ZMEDIALOCALPATH IS NOT NULL
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
        ORDER BY ZCONTACTJID ASC
    """
    c.execute(media_query)

    # Avatar paths are relative to media_base, so chats without media need it too
    norm_base = f"{media_folder.replace(os.sep, '/').rstrip('/')}/"
    html_media_base = f"file:///{norm_base.lstrip('/')}" if os.path.isabs(norm_base) else norm_base
    for chat in data._chats.values():
        if chat.media_base == "":
            chat.media_base = html_media_base

    # Process each media item
    mime = MimeTypes()
    missing = 0
    own_identity = data.get_system("own_identity")
    created_dirs = set()
    with tqdm(total=total_row_number, desc="Processing media", unit="media", leave=False) as pbar:
        for content in c:
            if not process_media_item(
                content, data, media_folder, mime, separate_media, created_dirs, fix_dot_files,
                embed_exif, rename_media, timing, own_identity=own_identity):
                missing += 1
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} media in {convert_time_unit(total_time)}")
    log_missing_media(missing, total_row_number, media_folder)


def process_media_item(
        content, data, media_folder, mime, separate_media, created_dirs, fix_dot_files=False,
        embed_exif=False, rename_media=False, timing=None, *, own_identity=None):
    """Process a single media item. Returns whether its file exists."""
    file_path = f"{media_folder}/Message/{content['ZMEDIALOCALPATH']}"
    current_chat = data.get_chat(content["ZCONTACTJID"])
    message = current_chat.get_message(content["ZMESSAGE"])
    message.media = True

    # Add caption if available
    if content["ZTITLE"] is not None:
        raw_metadata = content["ZMETADATA"]
        mentioned_jids = parse_zmetadata(raw_metadata).mentioned_jids if raw_metadata else ()
        message.caption = _resolve_mentions(
            content["ZTITLE"], data, own_identity, mentioned_jids
        )

    if os.path.isfile(file_path):
        # Set MIME type
        if content["ZVCARDSTRING"] is None:
            guess = mime.guess_type(file_path)[0]
            message.mime = guess if guess is not None else "application/octet-stream"
        else:
            message.mime = content["ZVCARDSTRING"]

        if fix_dot_files and file_path.endswith("."):
            extension = mime.guess_extension(message.mime)
            if message.mime == "application/octet-stream" or not extension:
                new_file_path = file_path[:-1]
            else:
                new_file_path = file_path[:-1] + extension
            os.rename(file_path, new_file_path)
            file_path = new_file_path

        # Handle separate media option
        if separate_media:
            chat_display_name = safe_name(
                current_chat.name or message.sender or content["ZCONTACTJID"].split('@')[0])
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
            final_path = process_media_with_timestamp(
                file_path, file_path, message.timestamp,
                timing, embed_exif, rename_media
            )
        else:
            final_path = file_path
        message.data = _to_html_media_path(final_path, media_folder)
        return True
    else:
        # Handle missing media
        message.data = "The media is missing"
        message.mime = "media"
        message.meta = True
        return False


def vcard(db, data, media_folder, filter_date, filter_chat, filter_empty):
    """Process vCard contacts from WhatsApp messages."""
    c = db.cursor()

    # Build filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    date_filter = f'AND ZWAMESSAGE.ZMESSAGEDATE {filter_date}' if filter_date is not None else ''

    # Fetch vCard mentions
    vcard_query = f"""
        SELECT DISTINCT ZWAVCARDMENTION.ZMEDIAITEM,
            ZWAMEDIAITEM.ZMESSAGE,
            ZCONTACTJID,
            ZVCARDNAME,
            ZVCARDSTRING
        FROM ZWAVCARDMENTION
            INNER JOIN ZWAMEDIAITEM
                ON ZWAVCARDMENTION.ZMEDIAITEM = ZWAMEDIAITEM.Z_PK
            INNER JOIN ZWAMESSAGE
                ON ZWAMEDIAITEM.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE 1=1
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
    """
    c.execute(vcard_query)
    contents = c.fetchall()
    total_row_number = len(contents)
    if total_row_number == 0:
        logging.info("No vCards found. Skipping...")
        c.close()
        return
    logging.info(
        f"Processing vCards...(0/{total_row_number})", extra={"clear": True})

    # Create vCards directory
    path = f'{media_folder}/Message/vCards'
    Path(path).mkdir(parents=True, exist_ok=True)

    # Process each vCard
    with tqdm(total=total_row_number, desc="Processing vCards", unit="vcard", leave=False) as pbar:
        for content in contents:
            process_vcard_item(content, path, data, media_folder)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} vCards in {convert_time_unit(total_time)}")


def _resolve_vcard_path(path: str, base_name: str, vcard_string: str) -> str:
    """Return a collision-free vCard file path, reusing an identical card on disk."""
    content = vcard_string.encode("utf-8")
    candidate = os.path.join(path, f"{base_name}.vcf")
    suffix = 2
    while os.path.isfile(candidate):
        try:
            with open(candidate, "rb") as existing_file:
                if existing_file.read() == content:
                    # On case-insensitive filesystems, match the actual filename on disk
                    # so links remain valid if the export is moved to a case-sensitive host.
                    expected_name = os.path.basename(candidate)
                    try:
                        entries = os.listdir(path)
                    except OSError:
                        entries = []
                    if expected_name not in entries:
                        lowered = expected_name.casefold()
                        for entry in entries:
                            if entry.casefold() == lowered:
                                return os.path.join(path, entry)
                    return candidate
        except OSError:
            pass
        candidate = os.path.join(path, f"{base_name}_{suffix}.vcf")
        suffix += 1
    with open(candidate, "wb") as f:
        f.write(content)
    return candidate


def process_vcard_item(content, path, data, media_folder):
    """Process a single vCard item.

    The links are relative to media_folder, the pages' <base href>.
    """
    file_paths = []
    raw_names = content["ZVCARDNAME"]
    vcard_names = (
        raw_names.split("_$!<Name-Separator>!$_")
        if raw_names is not None
        else ["Undefined vCard File"]
    )
    vcard_strings = content["ZVCARDSTRING"].split("_$!<VCard-Separator>!$_")

    # If this is a list of contacts
    if len(vcard_names) > len(vcard_strings):
        # Dismiss the first element, which is the group name
        vcard_names.pop(0)

    # Save each vCard file
    for name, vcard_string in zip(vcard_names, vcard_strings):
        if not name:
            name = "Undefined vCard File"
        file_name = "".join(x for x in name if x.isalnum())
        file_name = file_name.encode('utf-8')[:230].decode('utf-8', 'ignore')
        if not file_name:
            file_name = "UndefinedvCardFile"
        file_path = _resolve_vcard_path(path, file_name, vcard_string)
        file_paths.append(file_path)

    message = data.get_chat(
        content["ZCONTACTJID"]).get_message(content["ZMESSAGE"])
    # Unlike Android (which stores one vCard per SQL row), iOS packs multiple
    # vCards for a message into a single delimiter-separated row, so all links
    # in this row can be joined at once in O(N) without external buffering.
    links = [
        Markup(f'<a href="{escape(_to_html_media_path(file_path, media_folder))}">{escape(name or "Undefined vCard File")}</a>')
        for name, file_path in zip(vcard_names, file_paths)
    ]
    if links:
        joined = Markup("<br>").join(links)
        if message.mime == "text/x-vcard" and message.data:
            message.data = message.data + Markup("<br>") + joined
        else:
            message.data = (
                Markup("This media include the following vCard file(s):<br>")
                + joined
            )
            message.mime = "text/x-vcard"
    message.media = True
    message.meta = True


def calls(db, data, timezone_offset, filter_chat, filter_date):
    """Process WhatsApp call records."""
    c = db.cursor()

    # Build filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZGROUPCALLCREATORUSERJIDSTRING"], None, "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZGROUPCALLCREATORUSERJIDSTRING"], None, "ios")
    date_filter = f'AND ZDATE {filter_date}' if filter_date is not None else ''

    # Get call count
    call_count_query = f"""
        SELECT count()
        FROM ZWACDCALLEVENT
        WHERE 1=1
            {chat_filter_include}
            {chat_filter_exclude}
            {date_filter}
    """
    c.execute(call_count_query)
    total_row_number = c.fetchone()[0]
    if total_row_number == 0:
        return

    # Fetch call records
    calls_query = f"""
        SELECT ZCALLIDSTRING,
            ZGROUPCALLCREATORUSERJIDSTRING,
            ZGROUPJIDSTRING,
            ZDATE,
            ZOUTCOME,
            ZBYTESRECEIVED + ZBYTESSENT AS bytes_transferred,
            ZDURATION,
            ZVIDEO,
            ZMISSED,
            ZINCOMING
        FROM ZWACDCALLEVENT
            INNER JOIN ZWAAGGREGATECALLEVENT
                ON ZWACDCALLEVENT.Z1CALLEVENTS = ZWAAGGREGATECALLEVENT.Z_PK
        WHERE 1=1
            {chat_filter_include}
            {chat_filter_exclude}
            {date_filter}
    """
    c.execute(calls_query)

    # Create calls chat
    chat = ChatStore(Device.ANDROID, "WhatsApp Calls")

    with tqdm(total=total_row_number, desc="Processing calls", unit="call", leave=False) as pbar:
        for content in c:
            process_call_record(content, chat, data, timezone_offset)
            pbar.update(1)
        total_time = pbar.format_dict['elapsed']

    # Add calls chat to data
    data.add_chat("000000000000000", chat)
    logging.info(
        f"Processed {total_row_number} calls in {convert_time_unit(total_time)}")


def process_call_record(content, chat, data, timezone_offset):
    """Process a single call record."""
    zdate = content["ZDATE"]
    ts = _message_timestamp(int(zdate) if zdate is not None else None)
    call = Message(
        from_me=content["ZINCOMING"] == 0,
        timestamp=ts,
        time=ts,
        key_id=content["ZCALLIDSTRING"],
        timezone_offset=timezone_offset
    )

    # Set sender info
    _jid = content["ZGROUPCALLCREATORUSERJIDSTRING"]
    name = data.get_chat(_jid).name if _jid in data else None
    if _jid is not None and "@" in _jid:
        fallback = _jid.split('@')[0]
    else:
        fallback = None
    call.sender = normalize_phone_label(name or fallback)

    # Set call metadata
    call.meta = True
    call.data = format_call_data(call, content)

    # Add call to chat
    chat.add_message(call.key_id, call)


def _resolve_voter_name(voter_jid, is_creator, message, data):
    """Resolve a voter JID to a display name.

    Args:
        voter_jid (str or None): The voter's JID (often LID format like '123@lid').
        is_creator (bool): Whether this voter is the poll creator.
        message (Message): The poll message object.
        data (ChatCollection): The chat data collection for name lookups.

    Returns:
        str: The resolved display name.
    """
    if voter_jid is None:
        if is_creator:
            # Field 6 in the protobuf is always the device owner's vote,
            # not the poll message sender's vote
            return "You"
        return "Unknown"

    # Try direct lookup in data
    if voter_jid in data:
        chat = data.get_chat(voter_jid)
        if chat is not None and chat.name:
            return chat.name

    # Try with @s.whatsapp.net suffix
    if "@" not in voter_jid:
        jid_with_suffix = f"{voter_jid}@s.whatsapp.net"
        if jid_with_suffix in data:
            chat = data.get_chat(jid_with_suffix)
            if chat is not None and chat.name:
                return chat.name

    # Fallback: strip domain part
    if "@" in voter_jid:
        return voter_jid.split("@")[0]
    return voter_jid


def _decode_reactions(receipt_blob: bytes):
    """Decode reactions from a ZRECEIPTINFO protobuf blob.

    Protobuf schema:
        message ReactionRecord {
            string sender_jid = 2; // Absent for your own reactions
            string emoji = 3;      // Empty when the reaction was removed
        }

        message ReactionsContainer {
            repeated ReactionRecord records = 1;
        }

        message ReceiptInfo {
            ReactionsContainer reactions = 7;
        }

    Args:
        receipt_blob (bytes): The ZRECEIPTINFO protobuf blob.

    Returns:
        list: (sender_jid or None, emoji) tuples.
    """
    reactions = []
    for field, wire_type, container in decode_protobuf_fields(receipt_blob):
        if field != 7 or wire_type != 'bytes':
            continue
        for sub_field, sub_type, record in decode_protobuf_fields(container):
            if sub_field != 1 or sub_type != 'bytes':
                continue
            values = {n: v for n, t, v in decode_protobuf_fields(record) if t == 'bytes'}
            emoji = values.get(3, b"").decode("utf-8", errors="ignore")
            if emoji:
                sender = values.get(2, b"").decode("utf-8", errors="ignore")
                reactions.append((sender or None, emoji))
    return reactions


def reactions(db, data, filter_date, filter_chat):
    """Add reactions stored in ZWAMESSAGEINFO.ZRECEIPTINFO to their messages.

    Args:
        db: SQLite database connection.
        data (ChatCollection): The chat data collection.
        filter_date: Date filter SQL fragment or None.
        filter_chat: Tuple of (include_filter, exclude_filter).
    """
    c = db.cursor()
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    date_filter = f'AND ZWAMESSAGE.ZMESSAGEDATE {filter_date}' if filter_date is not None else ''

    logging.info("Processing reactions...", extra={"clear": True})
    c.execute(f"""
        SELECT ZWACHATSESSION.ZCONTACTJID,
            ZWAMESSAGE.Z_PK AS ZMESSAGE,
            ZWAMESSAGEINFO.ZRECEIPTINFO
        FROM ZWAMESSAGE
            JOIN ZWAMESSAGEINFO ON ZWAMESSAGEINFO.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE ZWAMESSAGEINFO.ZRECEIPTINFO IS NOT NULL
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
    """)

    total = 0
    while (content := c.fetchone()) is not None:
        current_chat = data.get_chat(content["ZCONTACTJID"])
        message = current_chat.get_message(content["ZMESSAGE"]) if current_chat is not None else None
        if message is None:
            continue
        for sender_jid, emoji in _decode_reactions(content["ZRECEIPTINFO"]):
            if sender_jid is None:
                sender_name = "You"
            else:
                name = data.get_chat(sender_jid).name if sender_jid in data else None
                sender_name = normalize_phone_label(name or sender_jid.split('@')[0])
            message.reactions[sender_name] = emoji
            total += 1
    logging.info(f"Processed {total} reactions")


def polls(db, data, filter_date, filter_chat, filter_empty):
    """Process WhatsApp poll messages (type 46) from the database.

    Queries ZWAMESSAGEINFO.ZRECEIPTINFO for poll messages, decodes the
    protobuf blobs, and enriches the corresponding Message objects with
    structured poll data.

    Args:
        db: SQLite database connection.
        data (ChatCollection): The chat data collection.
        filter_date: Date filter SQL fragment or None.
        filter_chat: Tuple of (include_filter, exclude_filter).
        filter_empty: Whether to filter empty chats.
    """
    c = db.cursor()

    # Build filter conditions
    chat_filter_include = get_chat_condition(
        filter_chat[0], True, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    chat_filter_exclude = get_chat_condition(
        filter_chat[1], False, ["ZWACHATSESSION.ZCONTACTJID", "ZMEMBERJID"], "ZGROUPINFO", "ios")
    date_filter = f'AND ZWAMESSAGE.ZMESSAGEDATE {filter_date}' if filter_date is not None else ''

    # Count poll messages
    count_query = f"""
        SELECT count()
        FROM ZWAMESSAGE
            JOIN ZWAMESSAGEINFO ON ZWAMESSAGEINFO.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE ZWAMESSAGE.ZMESSAGETYPE = 46
            AND ZWAMESSAGEINFO.ZRECEIPTINFO IS NOT NULL
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
    """
    c.execute(count_query)
    total_row_number = c.fetchone()[0]

    if total_row_number == 0:
        return

    logging.info(
        f"Processing polls...(0/{total_row_number})", extra={"clear": True})

    # Fetch poll data
    poll_query = f"""
        SELECT ZWACHATSESSION.ZCONTACTJID,
            ZWAMESSAGE.Z_PK AS ZMESSAGE,
            ZWAMESSAGEINFO.ZRECEIPTINFO
        FROM ZWAMESSAGE
            JOIN ZWAMESSAGEINFO ON ZWAMESSAGEINFO.ZMESSAGE = ZWAMESSAGE.Z_PK
            INNER JOIN ZWACHATSESSION
                ON ZWAMESSAGE.ZCHATSESSION = ZWACHATSESSION.Z_PK
            LEFT JOIN ZWAGROUPMEMBER
                ON ZWAMESSAGE.ZGROUPMEMBER = ZWAGROUPMEMBER.Z_PK
        WHERE ZWAMESSAGE.ZMESSAGETYPE = 46
            AND ZWAMESSAGEINFO.ZRECEIPTINFO IS NOT NULL
            {date_filter}
            {chat_filter_include}
            {chat_filter_exclude}
        ORDER BY ZWAMESSAGE.ZMESSAGEDATE ASC
    """
    c.execute(poll_query)

    with tqdm(total=total_row_number, desc="Processing polls", unit="poll", leave=False) as pbar:
        for content in c:
            contact_id = content["ZCONTACTJID"]
            message_pk = content["ZMESSAGE"]
            receipt_blob = content["ZRECEIPTINFO"]

            current_chat = data.get_chat(contact_id)
            if current_chat is None:
                pbar.update(1)
                continue

            message = current_chat.get_message(message_pk)
            if message is None:
                pbar.update(1)
                continue

            try:
                poll_data = decode_poll_from_receipt_blob(receipt_blob)
            except Exception as e:
                logging.warning(f"Failed to decode poll {message_pk}: {e}")
                pbar.update(1)
                continue

            if poll_data is None:
                pbar.update(1)
                continue

            # Build structured poll result with vote tallies
            options = poll_data['options']
            votes = poll_data['votes']

            # Tally votes per option
            option_votes = {i: [] for i in range(len(options))}
            seen_voters = set()
            for vote in votes:
                voter_name = _resolve_voter_name(
                    vote.get('voter_jid'), vote.get('is_creator', False), message, data)
                voter_key = vote.get('voter_jid') or (
                    "__creator__" if vote.get('is_creator') else "__unknown__")
                if voter_key not in seen_voters:
                    seen_voters.add(voter_key)
                for idx in vote.get('selected_indices', []):
                    if 0 <= idx < len(options):
                        option_votes[idx].append(voter_name)

            # Find max vote count for percentage calculation
            max_votes = max((len(v) for v in option_votes.values()), default=0)

            # Build option list with tallies
            option_list = []
            for i, opt_text in enumerate(options):
                voters = option_votes.get(i, [])
                vote_count = len(voters)
                vote_pct = (vote_count / max_votes *
                            100) if max_votes > 0 else 0
                option_list.append({
                    'text': opt_text,
                    'vote_count': vote_count,
                    'vote_pct': vote_pct,
                    'voters': voters,
                })

            total_voters = len(seen_voters)

            # Set poll data on message
            message.poll = {
                'type': 'poll',
                'question': poll_data['question'],
                'options': option_list,
                'total_voters': total_voters,
            }
            message.data = f"\U0001f4ca {poll_data['question']}"

            pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Processed {total_row_number} polls in {convert_time_unit(total_time)}")


def format_call_data(call, content):
    """Format call data message based on call attributes."""
    # Basic call info
    call_data = (
        f"A {'group ' if content['ZGROUPJIDSTRING'] is not None else ''}"
        f"{'video' if content['ZVIDEO'] == 1 else 'voice'} "
        f"call {'to' if call.from_me else 'from'} "
        f"{call.sender} was "
    )

    # Call outcome
    if content['ZOUTCOME'] in (1, 4):
        call_data += "not answered." if call.from_me else "missed."
    elif content['ZOUTCOME'] == 2:
        call_data += "failed."
    elif content['ZOUTCOME'] == 0:
        call_time = convert_time_unit(int(content['ZDURATION']))
        call_bytes = bytes_to_readable(content['bytes_transferred'])
        call_data += (
            f"initiated and lasted for {call_time} "
            f"with {call_bytes} data transferred."
        )
    else:
        call_data += "in an unknown state."

    return call_data
