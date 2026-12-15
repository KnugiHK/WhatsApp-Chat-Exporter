"""Edges of a chat split into pages with --size (create_html is shared by Android and iOS)."""
from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.android_handler import _generate_paginated_chat
from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import ROW_SIZE, Device


def _chat(lengths):
    chat = ChatStore(Device.ANDROID)
    for i, length in enumerate(lengths, 1):
        message = Message(from_me=False, timestamp=1700000000 + i, time="10:00", key_id=f"k{i}", message_type=0)
        message.data = "x" * length
        chat.add_message(i, message)
    return chat


def _pages(monkeypatch, lengths, maximum_size):
    pages = {}

    def render(output_file_name, template, name, messages, *args, **kwargs):
        pages[output_file_name.rsplit("/", 1)[-1]] = (
            [m.key_id for m in messages], kwargs["next"], kwargs["previous"])

    monkeypatch.setattr(android_handler, "rendering", render)
    _generate_paginated_chat(_chat(lengths), "chat", "Chat", "jid", "out", None, None, None, False,
                             maximum_size, "Chat history")
    return pages


def test_chat_on_one_page_has_no_previous_or_next(monkeypatch):
    assert _pages(monkeypatch, [10, 10], 10 * ROW_SIZE) == {"chat.html": (["k1", "k2"], False, False)}


def test_last_message_that_starts_a_new_page_is_written(monkeypatch):
    pages = _pages(monkeypatch, [10, 10, 10 * ROW_SIZE], 5 * ROW_SIZE)
    written = [key for messages, _, _ in pages.values() for key in messages]
    assert sorted(written) == ["k1", "k2", "k3"]
    last = pages[f"chat-{len(pages)}.html"]
    assert last == (["k3"], False, f"chat-{len(pages) - 1}.html")


def test_every_next_and_previous_points_to_a_written_page(monkeypatch):
    for lengths in ([10] * 9, [10, 10, 10 * ROW_SIZE], [10 * ROW_SIZE] * 3, [10]):
        pages = _pages(monkeypatch, lengths, 3 * ROW_SIZE)
        for _, next_page, previous_page in pages.values():
            for target in (next_page, previous_page):
                assert target is False or target in pages, (lengths, target, sorted(pages))
