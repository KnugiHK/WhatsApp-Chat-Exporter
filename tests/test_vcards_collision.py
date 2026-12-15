# vCard collision and deduplication tests for both iOS and Android.
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

from Whatsapp_Chat_Exporter import android_handler, ios_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message


@dataclass
class VCardHarness:
    platform: str
    store: ChatCollection
    msgs: dict[int, Message]
    process: Callable[[int, str, str | None], None]


def _make_store(platform: str, jid: str, msg_ids: list[int]) -> tuple[ChatCollection, dict[int, Message]]:
    store = ChatCollection()
    chat = ChatStore(platform, "Test Chat")
    msgs = {}
    for mid in msg_ids:
        msg = Message(from_me=True, timestamp=1700000000 + mid, time="12:00", key_id=f"k{mid}")
        chat.add_message(mid, msg)
        msgs[mid] = msg
    store.add_chat(jid, chat)
    return store, msgs


def _extract_all_hrefs(markup_val) -> list[str]:
    return re.findall(r'href="([^"]+)"', str(markup_val))


def _extract_href(markup_val) -> str:
    hrefs = _extract_all_hrefs(markup_val)
    assert len(hrefs) == 1
    return hrefs[0]


@pytest.fixture(params=["android", "ios"])
def harness(request, tmp_path: Path):
    jid = "123@s.whatsapp.net"
    vcard_dir = tmp_path / "vCards"
    vcard_dir.mkdir()

    def build(msg_ids: list[int]) -> VCardHarness:
        store, msgs = _make_store(request.param, jid, msg_ids)

        if request.param == "android":
            def process(mid: int, vcard: str, name: str | None = "Alice") -> None:
                android_handler._process_vcard_row(
                    {
                        "message_row_id": mid,
                        "key_remote_jid": jid,
                        "vcard": vcard,
                        "media_name": name,
                    },
                    str(vcard_dir),
                    store,
                    str(tmp_path),
                )
        else:
            def process(mid: int, vcard: str, name: str | None = "Alice") -> None:
                ios_handler.process_vcard_item(
                    {
                        "ZMESSAGE": mid,
                        "ZCONTACTJID": jid,
                        "ZVCARDSTRING": vcard,
                        "ZVCARDNAME": name,
                    },
                    str(vcard_dir),
                    store,
                    str(tmp_path),
                )

        return VCardHarness(request.param, store, msgs, process), vcard_dir

    return build


# --- Shared Android + iOS test cases ---


@pytest.mark.parametrize(
    "name1,name2",
    [("Alice", "Alice"), ("Sam", "Sam 🌻")],
    ids=["identical_name", "colliding_sanitized_name"],
)
def test_different_vcards_with_colliding_names_keep_separate_files(harness, name1, name2):
    h, vcard_dir = harness([1, 2])

    h.process(1, "BEGIN:VCARD\nFN:Sam One\nTEL:111\nEND:VCARD", name1)
    h.process(2, "BEGIN:VCARD\nFN:Sam Two\nTEL:222\nEND:VCARD", name2)

    # The links are relative to the media folder, the parent of vCards
    href1 = vcard_dir.parent / _extract_href(h.msgs[1].data)
    href2 = vcard_dir.parent / _extract_href(h.msgs[2].data)
    assert href1 != href2
    assert "TEL:111" in href1.read_text(encoding="utf-8")
    assert "TEL:222" in href2.read_text(encoding="utf-8")


def test_identical_vcard_reuses_its_file(harness):
    h, vcard_dir = harness([1, 2])
    card = "BEGIN:VCARD\nFN:Alice\nEND:VCARD"

    h.process(1, card, "Alice")
    h.process(2, card, "Alice")

    files = list(vcard_dir.glob("*.vcf"))
    assert [f.name for f in files] == ["Alice.vcf"]
    assert files[0].read_text(encoding="utf-8") == card
    assert _extract_href(h.msgs[1].data) == _extract_href(h.msgs[2].data)


def test_identical_crlf_vcard_reuses_its_file(harness):
    h, vcard_dir = harness([1, 2])
    card = "BEGIN:VCARD\r\nFN:Alice\r\nEND:VCARD\r\n"

    h.process(1, card, "Alice")
    h.process(2, card, "Alice")

    files = list(vcard_dir.glob("*.vcf"))
    assert [f.name for f in files] == ["Alice.vcf"]
    assert files[0].read_bytes() == card.encode("utf-8")
    assert _extract_href(h.msgs[1].data) == _extract_href(h.msgs[2].data)


def test_message_with_several_vcards_links_all_of_them(harness):
    h, _ = harness([1])

    h.process(1, "BEGIN:VCARD\nFN:Alice\nEND:VCARD", "Alice")
    h.process(1, "BEGIN:VCARD\nFN:Bob\nEND:VCARD", "Bob")

    rendered = str(h.msgs[1].data)
    hrefs = [Path(p).name for p in _extract_all_hrefs(rendered)]
    assert rendered.startswith("This media include the following vCard file(s):<br>")
    assert hrefs == ["Alice.vcf", "Bob.vcf"]
    assert rendered.count("<br>") == 2


def test_missing_vcard_name_falls_back_to_default_filename(harness):
    h, vcard_dir = harness([1])

    h.process(1, "BEGIN:VCARD\nFN:Unnamed\nEND:VCARD", None)

    href = vcard_dir.parent / _extract_href(h.msgs[1].data)
    assert href.exists()
    assert href.suffix == ".vcf"


# --- Platform-specific edge cases ---


def test_ios_identical_vcard_with_case_variant_name_reuses_disk_filename(tmp_path: Path):
    jid = "123@s.whatsapp.net"
    vcard_dir = tmp_path / "vCards"
    vcard_dir.mkdir()
    store, msgs = _make_store("ios", jid, [1, 2])
    card = "BEGIN:VCARD\nFN:Jo Bloggs\nTEL:999\nEND:VCARD"

    ios_handler.process_vcard_item(
        {"ZVCARDNAME": "JO BLOGGS", "ZVCARDSTRING": card, "ZCONTACTJID": jid, "ZMESSAGE": 1},
        str(vcard_dir),
        store,
        str(tmp_path),
    )
    ios_handler.process_vcard_item(
        {"ZVCARDNAME": "Jo Bloggs", "ZVCARDSTRING": card, "ZCONTACTJID": jid, "ZMESSAGE": 2},
        str(vcard_dir),
        store,
        str(tmp_path),
    )

    href1 = Path(_extract_href(msgs[1].data)).name
    href2 = Path(_extract_href(msgs[2].data)).name
    disk_files = [p.name for p in vcard_dir.iterdir()]
    assert href1 in disk_files
    assert href2 in disk_files


def test_android_preexisting_vcard_data_preserves_content_and_appends_link(tmp_path: Path):
    jid = "123@s.whatsapp.net"
    store, msgs = _make_store("android", jid, [1])
    msgs[1].mime = "text/x-vcard"
    msgs[1].data = "Existing contact text"

    android_handler._process_vcard_row(
        {
            "message_row_id": 1,
            "key_remote_jid": jid,
            "vcard": "BEGIN:VCARD a",
            "media_name": "Alice",
        },
        str(tmp_path),
        store,
        str(tmp_path),
    )

    result = str(msgs[1].data)
    assert result.startswith("Existing contact text<br>")
    assert "Alice.vcf" in result
    assert "This media include the following vCard file(s):" not in result