from __future__ import annotations
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from collections.abc import MutableMapping
from Whatsapp_Chat_Exporter.sanitizer import sanitize_except


class Timing:
    """
    Handles timestamp formatting with timezone support.
    """

    def __init__(self, timezone_offset: int | float | None = None) -> None:
        """
        Initialize Timing object.

        Args:
            timezone_offset (int | float | None): Hours offset from UTC. Defaults to None (auto-detect).
        """
        if timezone_offset is None:
            self.tz: timezone | None = None
        elif timezone_offset == 0:
            self.tz = timezone.utc
        else:
            self.tz = timezone(timedelta(hours=timezone_offset))
        self._minute_cache: dict[tuple[str, int], str] = {}

    def format_timestamp(self, timestamp: int | float | None, fmt: str) -> str | None:
        """
        Format a Unix timestamp (seconds or milliseconds) using the given strftime pattern.

        Returns:
            str | None: Formatted string, or None if timestamp is None.
        """
        if timestamp is None or timestamp <= 0:
            return None

        # Normalize milliseconds to seconds
        if timestamp > 9_999_999_999:
            timestamp /= 1000

        if fmt in ("%H:%M", "%Y/%m/%d %H:%M"):
            minute_bucket = int(timestamp) // 60
            cache_key = (fmt, minute_bucket)
            if (cached := self._minute_cache.get(cache_key)) is not None:
                return cached

        try:
            dt = datetime.fromtimestamp(timestamp, self.tz)
            formatted = dt.strftime(fmt)
            if fmt in ("%H:%M", "%Y/%m/%d %H:%M"):
                self._minute_cache[(fmt, minute_bucket)] = formatted
            return formatted
        except (OverflowError, OSError, ValueError) as err:
            raise ValueError(f"Failed to format timestamp {timestamp!r}: {err}") from err

_DEFAULT_TIMING = Timing(0)

class ChatCollection(MutableMapping):
    """
    A collection of chats that provides dictionary-like access with additional chat management methods.
    Inherits from MutableMapping to implement a custom dictionary-like behavior.
    """

    def __init__(self) -> None:
        """Initialize an empty chat collection."""
        self._chats: dict[str, ChatStore] = {}
        self._master_lookup: dict[str, str] = {}
        self._system: dict[str, Any] = {"master_lookup": self._master_lookup}

    def __getitem__(self, key: str) -> ChatStore:
        """Get a chat by its ID. Required for dict-like access."""
        return self._chats[key]

    def __setitem__(self, key: str, value: ChatStore) -> None:
        """Set a chat by its ID. Required for dict-like access."""
        if not isinstance(value, ChatStore):
            raise TypeError("Value must be a ChatStore object")
        self._chats[key] = value

    def __delitem__(self, key: str) -> None:
        """Delete a chat by its ID. Required for dict-like access."""
        del self._chats[key]

    def __iter__(self):
        """Iterate over chat IDs. Required for dict-like access."""
        return iter(self._chats)

    def __len__(self) -> int:
        """Get number of chats. Required for dict-like access."""
        return len(self._chats)

    def get_chat(self, chat_id: str) -> ChatStore | None:
        """
        Get a chat by its ID.

        Args:
            chat_id (str): The ID of the chat to retrieve

        Returns:
            ChatStore | None: The chat if found, None otherwise
        """
        if (chat := self._chats.get(chat_id)) is not None:
            return chat
        if (resolved := self._master_lookup.get(chat_id)) is not None:
            return self._chats.get(resolved)
        return None

    def add_chat(self, chat_id: str, chat: ChatStore, alias: str | None = None) -> ChatStore:
        """
        Add a new chat to the collection.

        Args:
            chat_id (str): The ID for the chat
            chat (ChatStore): The chat to add
            alias (Optional[str]): An optional alias to associate with the chat ID

        Raises:
            TypeError: If chat is not a ChatStore object
            ValueError: If chat ID already exists in the collection
        """
        if not isinstance(chat, ChatStore):
            raise TypeError("Chat must be a ChatStore object")
        if chat_id in self._chats:
            raise ValueError(
                "Chat ID already exists. Use get_chat to retrieve existing chat.")
        if alias:
            self._master_lookup[alias] = chat_id
            chat.aliases.append(alias)
        self._chats[chat_id] = chat
        return self._chats[chat_id]

    def remove_chat(self, chat_id: str) -> None:
        """
        Remove a chat from the collection.

        Args:
            chat_id (str): The ID of the chat to remove
        """
        if chat_id in self._chats:
            del self._chats[chat_id]

    def add_alias(self, alias: str, chat_id: str) -> bool:
        """
        Add or modify an alias for a chat.

        Args:
            alias (str): The alias to add
            chat_id (str): The ID of the chat to associate the alias with
        """
        if chat_id not in self._chats:
            raise ValueError("Chat ID does not exist. Add chat first.")
        self._master_lookup[alias] = chat_id
        return True

    def remove_alias(self, alias: str) -> bool:
        """
        Remove an alias.

        Args:
            alias (str): The alias to remove
        """

        if (chat_id := self._master_lookup.pop(alias, None)) is not None:
            if (chat := self._chats.get(chat_id)) is not None and alias in chat.aliases:
                chat.aliases.remove(alias)
            return True
        return False

    def items(self):
        """Get chat items (id, chat) pairs."""
        return self._chats.items()

    def values(self):
        """Get all chats."""
        return self._chats.values()

    def keys(self):
        """Get all chat IDs."""
        return self._chats.keys()

    def to_dict(self) -> dict[str, Any]:
        """
        Convert the collection to a dictionary.

        Returns:
            dict[str, Any]: Dictionary representation of all chats
        """
        return {chat_id: chat.to_json() for chat_id, chat in self._chats.items()}

    def get_system(self, key: str) -> Any:
        """
        Get a system value by its key.

        Args:
            key (str): The key of the system value to retrieve

        Returns:
            Any: The system value if found, None otherwise
        """
        return self._system.get(key)

    def set_system(self, key: str, value: Any) -> None:
        """
        Set a system value by its key.

        Args:
            key (str): The key of the system value to set
            value (Any): The value to set
        """
        if key == "master_lookup":
            raise ValueError(
                "master_lookup cannot be replaced via set_system; "
                "use add_alias/remove_alias or mutate it in place."
            )
        self._system[key] = value


class ChatStore:
    """
    Stores chat information and messages.
    """

    def __init__(self, type: str, name: str | None = None, media: str | None = None) -> None:
        """
        Initialize ChatStore object.

        Args:
            type (str): Device type (IOS or ANDROID)
            name (str | None): Chat name
            media (str | None): Path to media folder

        Raises:
            TypeError: If name is not a string or None
        """
        if name is not None and not isinstance(name, str):
            raise TypeError("Name must be a string or None")
        self.name = name
        self._messages: dict[str, 'Message'] = {}
        self.type = type
        if media is not None:
            from Whatsapp_Chat_Exporter.utility import Device
            if self.type == Device.IOS:
                self.my_avatar = "Media/Profile/Photo.jpg"  # Relative to media_base
            elif self.type == Device.ANDROID:
                self.my_avatar = None  # TODO: Add Android support
            else:
                self.my_avatar = None
        else:
            self.my_avatar = None
        self.their_avatar = None
        self.their_avatar_thumb = None
        self.status = None
        self.media_base = ""
        self.aliases = []

    def __len__(self) -> int:
        """Get number of chats. Required for dict-like access."""
        return len(self._messages)

    def add_message(self, id: str, message: Message) -> None:
        """Add a message to the chat store."""
        self._messages[id] = message

    def get_message(self, id: str) -> Message:
        """Get a message from the chat store."""
        return self._messages.get(id)

    def delete_message(self, id: str) -> None:
        """Delete a message from the chat store."""
        if id in self._messages:
            del self._messages[id]

    def to_json(self) -> dict[str, Any]:
        """Convert chat store to JSON-serializable dict."""
        json_dict = {
            key: value
            for key, value in self.__dict__.items()
            if key != '_messages'
        }
        json_dict['messages'] = {id: msg.to_json()
                                 for id, msg in self._messages.items()}
        return json_dict

    @classmethod
    def from_json(cls, data: dict) -> ChatStore:
        """Create a chat store from JSON data."""
        chat = cls(data.get("type"), data.get("name"))
        for key, value in data.items():
            if hasattr(chat, key) and key not in ("messages", "type", "name"):
                setattr(chat, key, value)
        for id, msg_data in data.get("messages", {}).items():
            message = Message.from_json(msg_data)
            chat.add_message(id, message)
        return chat

    def get_last_message(self) -> Message:
        """Get the most recent message in the chat."""
        return next(reversed(self._messages.values()))

    def items(self):
        """Get message items pairs."""
        return self._messages.items()

    def values(self):
        """Get all messages in the chat."""
        return self._messages.values()

    def keys(self):
        """Get all message keys in the chat."""
        return self._messages.keys()

    def merge_with(self, incoming: ChatStore):
        """Merge another ChatStore into this one.

        Args:
            other (ChatStore): The ChatStore to merge with

        """
        if not isinstance(incoming, ChatStore):
            raise TypeError("Can only merge with another ChatStore object")

        # Update fields if they are not None in the other ChatStore
        self.name = incoming.name or self.name
        self.type = incoming.type or self.type
        self.my_avatar = incoming.my_avatar or self.my_avatar
        self.their_avatar = incoming.their_avatar or self.their_avatar
        self.their_avatar_thumb = incoming.their_avatar_thumb or self.their_avatar_thumb
        self.status = incoming.status or self.status

        # Merge messages
        for id, message in incoming._messages.items():
            existing = self._messages.get(id)
            if existing is not None and existing.key_id == message.key_id:
                message.keep_media_of(existing)
            self._messages[id] = message


class Message:
    """
    Represents a single message in a chat.
    """

    def __init__(
            self,
            *,
            from_me: bool | int,
            timestamp: int,
            time: int | float | str,
            key_id: int | str,
            received_timestamp: int | None = None,
            read_timestamp: int | None = None,
            timezone_offset: Timing = _DEFAULT_TIMING,
            message_type: int | None = None
    ) -> None:
        """
        Initialize Message object.

        Args:
            from_me (bool | int): Whether message was sent by the user
            timestamp (int): Message timestamp
            time (int | float | str): Message time
            key_id (int | str): Message unique identifier
            received_timestamp (int | None): When message was received. Defaults to None
            read_timestamp (int | None): When message was read. Defaults to None
            timezone_offset (int): Hours offset from UTC. Defaults to 0
            message_type (int | None): Type of message. Defaults to None

        Raises:
            TypeError: If time is not a string or number
        """
        self.from_me = bool(from_me)
        self.timestamp = timestamp / 1000 if timestamp > 9999999999 else timestamp

        if isinstance(time, (int, float)):
            self.time = timezone_offset.format_timestamp(
                self.timestamp, "%H:%M")
            if self.time is None:
                self.time = "00:00"  # Fallback for invalid timestamp
        elif isinstance(time, str):
            self.time = time
        else:
            raise TypeError("Time must be a string or number")

        self.media = False
        self.key_id = key_id
        self.meta = False
        self.data = None
        self.sender = None
        self.safe = False
        self.mime = None
        self.message_type = message_type
        if isinstance(received_timestamp, (int, float)):
            self.received_timestamp = timezone_offset.format_timestamp(
                received_timestamp, "%Y/%m/%d %H:%M")
        elif isinstance(received_timestamp, str):
            self.received_timestamp = received_timestamp
        else:
            self.received_timestamp = None
        if isinstance(read_timestamp, (int, float)):
            self.read_timestamp = timezone_offset.format_timestamp(
                read_timestamp, "%Y/%m/%d %H:%M")
        elif isinstance(read_timestamp, str):
            self.read_timestamp = read_timestamp
        else:
            self.read_timestamp = None

        # Extra attributes
        self.reply = None
        self.quoted_data = None
        self.caption = None
        self.thumb = None  # Android specific
        # Android specific: MIME type recorded by WhatsApp (kept if file is missing)
        self.original_mime = None
        # Android specific: display name for the linked file (document title or filename)
        self.file_name = None
        # Android specific: size in bytes and uppercase file extension (if file exists)
        self.file_size = None
        self.file_type = None
        # Android specific: True if data is the HD copy, with the standard copy (if any) in sd_data
        self.hd = False
        self.sd_data = None
        self.sticker = False
        self.reactions = {}
        self.poll = None
        self.edited = False

    def keep_media_of(self, existing: Message) -> None:
        """Keep the media file of an earlier export if this message lost it.

        Args:
            existing (Message): The same message in the earlier export
        """
        # "media" as the MIME type marks a file that is not in the export
        if self.mime == "media" and existing.media and existing.mime != "media":
            for key in ("data", "mime", "meta", "file_name", "file_size", "file_type", "hd", "sd_data"):
                # Exports of older versions have no file name, size and type
                if getattr(existing, key) is not None:
                    setattr(self, key, getattr(existing, key))

    def to_json(self) -> dict[str, Any]:
        """Convert message to JSON-serializable dict."""
        return {**self.__dict__}

    @classmethod
    def from_json(cls, data: dict) -> Message:
        message = cls(
            from_me=data["from_me"],
            timestamp=data["timestamp"],
            time=data["time"],
            key_id=data["key_id"],
            message_type=data.get("message_type"),
            received_timestamp=data.get("received_timestamp"),
            read_timestamp=data.get("read_timestamp")
        )
        added = ("from_me", "timestamp", "time", "key_id", "message_type",
                 "received_timestamp", "read_timestamp")
        for key, value in data.items():
            if hasattr(message, key) and key not in added:
                setattr(message, key, value)
        if message.safe and isinstance(message.data, str):
            message.data = sanitize_except(
                message.data,
                tags={"br", "a"},
                attributes={"a": {"href"}},
                # Restricts href protocols safely
                url_schemes={"http", "https", "mailto"},
            )
        return message
