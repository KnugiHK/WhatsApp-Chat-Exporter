import gc
import tracemalloc

from Whatsapp_Chat_Exporter.data_model import ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device, rendering, setup_template

W3CSS = "https://www.w3schools.com/w3css/4/w3.css"
TAILWINDCSS = "https://cdnjs.cloudflare.com/ajax/libs/tailwindcss-browser/4.3.5/index.global.min.js"


def _build_chat(num_messages: int, body_padding: int = 200) -> ChatStore:
    """Create a ChatStore populated with realistic text messages."""
    chat = ChatStore(Device.ANDROID, "Large Chat")
    chat.status = "Testing streaming render"
    base_ts = 1_700_000_000
    filler = "x" * body_padding

    for i in range(num_messages):
        msg = Message(
            from_me=(i % 2 == 0),
            timestamp=base_ts + i * 60,
            time="12:00",
            key_id=f"msg_{i}",
        )
        msg.data = f"Message {i}: {filler}"
        if i > 0 and i % 100 == 0:
            msg.reply = f"msg_{i - 1}"
            msg.quoted_data = f"Message {i - 1}"
        chat.add_message(str(i), msg)

    return chat


def test_rendering_output_matches_template_render(tmp_path):
    """Streaming output must be byte-for-byte identical to template.render()."""
    template = setup_template(template=None, no_avatar=False)
    chat = _build_chat(num_messages=50, body_padding=40)
    msgs = list(chat.values())
    output_file = tmp_path / "chat.html"
    expected_file = tmp_path / "expected.html"

    rendering(
        output_file_name=str(output_file),
        template=template,
        name=chat.name,
        msgs=msgs,
        contact="1234567890@s.whatsapp.net",
        w3css=W3CSS,
        tailwindcss=TAILWINDCSS,
        embed_css=False,
        chat=chat,
        headline="Chat history with ??",
    )

    # Temporary parity check against pre-0.14.0 non-streaming output.
    # Keep these kwargs synced with template.stream() if template arguments change.
    # This test is safe to remove once streaming is battle-tested in production.
    # TODO: remove in the future
    with open(expected_file, "w", encoding="utf-8") as f:
        f.write(
            template.render(
                name=chat.name,
                msgs=msgs,
                my_avatar=chat.my_avatar,
                their_avatar=chat.their_avatar,
                their_avatar_thumb=chat.their_avatar_thumb,
                w3css=W3CSS,
                tailwindcss=TAILWINDCSS,
                embed_css=False,
                next=False,
                previous=False,
                status=chat.status,
                media_base=chat.media_base,
                headline=f"Chat history with {chat.name}",
                msg_map={m.key_id: m for m in msgs}.get,
            )
        )

    assert output_file.read_bytes() == expected_file.read_bytes()


def test_rendering_streams_without_buffering_full_html(tmp_path):
    """Peak memory during rendering() should stay well below the output HTML size."""
    template = setup_template(template=None, no_avatar=False)
    # 5,000 messages with ~400-byte bodies yields a ~15+ MB HTML file quickly
    # without making the test suite slow.
    chat = _build_chat(num_messages=3_200, body_padding=48_000)
    msgs = list(chat.values())
    output_file = tmp_path / "large_chat.html"

    gc.collect()
    tracemalloc.start()
    try:
        rendering(
            output_file_name=str(output_file),
            template=template,
            name=chat.name,
            msgs=msgs,
            contact="1234567890@s.whatsapp.net",
            w3css=W3CSS,
            tailwindcss=TAILWINDCSS,
            embed_css=False,
            chat=chat,
            headline="Chat history with ??",
        )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    output_size = output_file.stat().st_size
    assert output_size > 100 * 1024 * 1024, "Test chat should produce a multi-MB HTML file"

    # template.render() buffers the full HTML string (and intermediates), exceeding
    # output_size by several times; template.stream().dump() stays a small fraction of it.
    print(f"Peak memory: {peak_bytes:,} bytes ({peak_bytes / 1024 / 1024:.2f} MB) for {output_size / 1024 / 1024:.2f} MB HTML")
    assert peak_bytes < output_size * 0.1, (
        f"Peak memory ({peak_bytes:,} bytes) was too high relative to "
        f"HTML size ({output_size:,} bytes); rendering() may be buffering the full page."
    )