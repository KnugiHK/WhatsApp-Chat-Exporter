from pathlib import Path
from unittest.mock import patch
import pytest
from markupsafe import Markup
from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.utility import ROW_SIZE

from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.android_handler import _generate_paginated_chat
from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import ROW_SIZE, Device


# Android HTML generation

class _Chat:
    def __init__(self, name):
        self.name = name

    def __len__(self):
        return 1

    def values(self):
        return [self.name]


class _Chats:
    def __init__(self, chats):
        self.chats = chats

    def __len__(self):
        return len(self.chats)

    def __iter__(self):
        return iter(self.chats)

    def get_chat(self, contact):
        return self.chats[contact]


class _PagedChat(_Chat):
    def __init__(self, name):
        super().__init__(name)
        self.messages = [
            SimpleMessage(1, "xx"),
            SimpleMessage(2, ""),
        ]

    def values(self):
        return self.messages

    def get_last_message(self):
        return self.messages[-1]


class _EmptyRenderableChat(_Chat):
    my_avatar = None
    their_avatar = None
    their_avatar_thumb = None
    status = False
    media_base = ""

    def values(self):
        return []


class SimpleMessage:
    def __init__(self, key_id, data):
        self.key_id = key_id
        self.data = data
        self.meta = False
        self.media = False


def test_get_unique_html_name_is_case_insensitive():
    used_names = set()

    assert android_handler._get_unique_html_name("Chat", used_names) == "Chat"
    assert android_handler._get_unique_html_name("chat", used_names) == "chat_1"
    assert android_handler._get_unique_html_name("CHAT", used_names) == "CHAT_2"


@pytest.mark.parametrize(
    "chat_names",
    [
        ("🌍 Clash Of Hemispheres 🌎", "🌎 Clash Of Hemispheres 🌍"),
        ("Same Chat", "same chat"),
    ],
)
def test_create_html_uses_unique_files_for_colliding_names(
    tmp_path, monkeypatch, chat_names
):
    output = tmp_path / "out"
    output.mkdir()
    contacts = ("123-1@g.us", "456-2@g.us")
    chats = _Chats(
        {
            contacts[0]: _Chat(chat_names[0]),
            contacts[1]: _Chat(chat_names[1]),
        }
    )
    monkeypatch.setattr(android_handler, "setup_template", lambda *args: None)
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")

    def render(output_file_name, template, name, messages, *args, **kwargs):
        Path(output_file_name).write_text(name, encoding="utf-8")

    monkeypatch.setattr(android_handler, "rendering", render)

    android_handler.create_html(chats, str(output))

    html_files = list(output.glob("*.html"))
    assert len(html_files) == 2
    assert {path.read_text(encoding="utf-8") for path in html_files} == set(chat_names)


def test_paginated_collision_names_keep_page_numbers_and_links_consistent(
    tmp_path, monkeypatch
):
    output = tmp_path / "out"
    output.mkdir()
    contacts = ("123-1@g.us", "456-2@g.us")
    chats = _Chats(
        {
            contact: _PagedChat("Same Chat")
            for contact in contacts
        }
    )
    rendered = {}
    monkeypatch.setattr(android_handler, "setup_template", lambda *args: None)
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")

    def render(output_file_name, *args, **kwargs):
        rendered[Path(output_file_name).name] = kwargs
        Path(output_file_name).touch()

    monkeypatch.setattr(android_handler, "rendering", render)

    android_handler.create_html(
        chats, str(output), maximum_size=ROW_SIZE + 1
    )

    for base_name in ("Same-Chat", "Same-Chat_1"):
        first_page = f"{base_name}-1.html"
        second_page = f"{base_name}-2.html"
        assert rendered[first_page]["next"] == second_page
        assert rendered[second_page]["previous"] == first_page
    assert set(rendered) == {
        "Same-Chat-1.html",
        "Same-Chat-2.html",
        "Same-Chat_1-1.html",
        "Same-Chat_1-2.html",
    }


def test_create_html_preserves_filename_when_there_is_no_collision(tmp_path, monkeypatch):
    output = tmp_path / "out"
    output.mkdir()
    contact = "123-1@g.us"
    chats = _Chats({contact: _Chat("Distinct Chat")})
    monkeypatch.setattr(android_handler, "setup_template", lambda *args: None)
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")

    def render(output_file_name, *args, **kwargs):
        Path(output_file_name).touch()

    monkeypatch.setattr(android_handler, "rendering", render)

    android_handler.create_html(chats, str(output))

    assert (output / "Distinct-Chat.html").exists()


def test_tailwind_checksum_mismatch_prevents_html_generation(tmp_path, monkeypatch):
    output = tmp_path / "out"
    output.mkdir()
    contact = "123-1@g.us"
    chats = _Chats({contact: _Chat("Chat")})
    monkeypatch.setattr(android_handler, "setup_template", lambda *args: None)
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_urlopen.return_value.__enter__.return_value.read.return_value = b"unexpected script"
        with pytest.raises(ValueError, match="Tailwind CSS checksum mismatch"):
            android_handler.create_html(chats, str(output), offline_static="assets")

    assert not list(output.glob("*.html"))


def test_embed_css_inlines_tailwind_script(tmp_path, monkeypatch):
    output = tmp_path / "out"
    output.mkdir()
    contact = "123-1@g.us"
    chats = _Chats({contact: _EmptyRenderableChat("Inline CSS")})
    tailwind_script = Markup("<script>window.tailwindReady = true;</script>")
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")
    monkeypatch.setattr(
        android_handler,
        "get_tailwind_location",
        lambda *args: tailwind_script,
    )

    android_handler.create_html(
        chats,
        str(output),
        headline="Chat history with ??",
        embed_css=True,
    )

    html = (output / "Inline-CSS.html").read_text(encoding="utf-8")
    assert str(tailwind_script) in html
    assert '<script src="' not in html

# Android pagination edges

"""Edges of a chat split into pages with --size (create_html is shared by Android and iOS)."""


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


# Parallel HTML rendering

def _make_renderable_collection(specs):
    """Build a ChatCollection with real picklable ChatStore/Message objects."""
    from Whatsapp_Chat_Exporter.data_model import ChatCollection

    collection = ChatCollection()
    for contact, name, count in specs:
        chat = ChatStore(Device.ANDROID, name=name)
        for i in range(1, count + 1):
            msg = Message(
                from_me=(i % 2 == 0),
                timestamp=1700000000 + i * 60,
                time="10:00",
                key_id=f"{contact}_k{i}",
                message_type=0,
            )
            msg.data = f"Hello {name} #{i}"
            chat.add_message(str(i), msg)
        collection.add_chat(contact, chat)
    return collection


def test_resolve_worker_count_bounds(monkeypatch):
    monkeypatch.setattr(android_handler.os, "cpu_count", lambda: 8)
    assert android_handler._resolve_worker_count(0) == 1
    assert android_handler._resolve_worker_count(1) == 1
    assert android_handler._resolve_worker_count(10, max_workers=0) == 1
    assert android_handler._resolve_worker_count(2) == 2
    assert android_handler._resolve_worker_count(10) == android_handler._DEFAULT_MAX_HTML_WORKERS
    assert android_handler._resolve_worker_count(10, max_workers=1) == 1
    assert android_handler._resolve_worker_count(10, max_workers=2) == 2
    assert android_handler._resolve_worker_count(10, max_workers=32) == 8


def test_zero_rendering_workers_disables_process_pool(tmp_path, monkeypatch):
    chats = _make_renderable_collection([
        ("1@s.whatsapp.net", "Alpha", 2),
        ("2@s.whatsapp.net", "Beta", 3),
    ])
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")
    monkeypatch.setattr(android_handler, "get_tailwind_location", lambda *args: "")

    def fail_if_process_pool_created(*args, **kwargs):
        pytest.fail("rendering-worker=0 must not create a process pool")

    monkeypatch.setattr(android_handler, "ProcessPoolExecutor", fail_if_process_pool_created)

    android_handler.create_html(
        chats,
        str(tmp_path / "out"),
        headline="Chat history with ??",
        max_workers=0,
    )

    assert len(list((tmp_path / "out").glob("*.html"))) == 2


def test_parallel_create_html_unique_filenames_and_single_chat_parity(tmp_path, monkeypatch):
    seq_dir = tmp_path / "seq"
    par_dir = tmp_path / "par"
    chats = _make_renderable_collection([
        ("123-1@g.us", "Same Chat", 3),
        ("456-2@g.us", "same chat", 8),
        ("789-3@g.us", "Another Chat", 1),
    ])
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "status.css")
    monkeypatch.setattr(android_handler, "get_tailwind_location", lambda *args: "tailwind.js")

    android_handler.create_html(
        chats, str(seq_dir), headline="Chat history with ??", max_workers=1
    )
    android_handler.create_html(
        chats, str(par_dir), headline="Chat history with ??", max_workers=2
    )

    seq_files = {p.name: p.read_bytes() for p in seq_dir.glob("*.html")}
    par_files = {p.name: p.read_bytes() for p in par_dir.glob("*.html")}
    assert set(seq_files) == {"Same-Chat.html", "same-chat_1.html", "Another-Chat.html"}
    assert par_files == seq_files


def test_parallel_create_html_paginated_parity(tmp_path, monkeypatch):
    seq_dir = tmp_path / "seq_paged"
    par_dir = tmp_path / "par_paged"
    chats = _make_renderable_collection([
        ("1@s.whatsapp.net", "Alpha", 12),
        ("2@s.whatsapp.net", "alpha", 10),
        ("3@s.whatsapp.net", "Beta", 5),
    ])
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "status.css")
    monkeypatch.setattr(android_handler, "get_tailwind_location", lambda *args: "tailwind.js")
    page_limit = 4 * ROW_SIZE

    android_handler.create_html(
        chats, str(seq_dir), maximum_size=page_limit, headline="Chat history with ??", max_workers=1
    )
    android_handler.create_html(
        chats, str(par_dir), maximum_size=page_limit, headline="Chat history with ??", max_workers=2
    )

    seq_files = {p.name: p.read_bytes() for p in seq_dir.glob("*.html")}
    par_files = {p.name: p.read_bytes() for p in par_dir.glob("*.html")}
    assert len(seq_files) > 3
    assert par_files == seq_files


def test_create_html_invalid_headline_fails_fast(tmp_path, monkeypatch):
    chats = _make_renderable_collection([("1@s.whatsapp.net", "Alpha", 2)])
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")
    monkeypatch.setattr(android_handler, "get_tailwind_location", lambda *args: "")

    with pytest.raises(ValueError, match="Headline must contain"):
        android_handler.create_html(chats, str(tmp_path / "out"), headline="No placeholder", max_workers=2)


class _BrokenPoolFuture:
    def result(self):
        raise RuntimeError("worker boom")


class _BrokenPoolExecutor:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def submit(self, fn, *args, **kwargs):
        return _BrokenPoolFuture()


def test_parallel_create_html_propagates_worker_exception(tmp_path, monkeypatch):
    chats = _make_renderable_collection([
        ("1@s.whatsapp.net", "Alpha", 2),
        ("2@s.whatsapp.net", "Beta", 3),
    ])
    monkeypatch.setattr(android_handler, "get_status_location", lambda *args: "")
    monkeypatch.setattr(android_handler, "get_tailwind_location", lambda *args: "")
    monkeypatch.setattr(android_handler, "ProcessPoolExecutor", _BrokenPoolExecutor)
    monkeypatch.setattr(android_handler, "as_completed", lambda futures: futures)

    with pytest.raises(RuntimeError, match="worker boom"):
        android_handler.create_html(
            chats, str(tmp_path / "out"), headline="Chat history with ??", max_workers=2
        )
