"""A document is shown by its name: its title (message.text_data), otherwise the file's own name."""
from mimetypes import MimeTypes

import pytest

from Whatsapp_Chat_Exporter.android_handler import _process_single_media
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Message
from Whatsapp_Chat_Exporter.utility import Device, rendering, setup_template

CHAT = "15550001111@s.whatsapp.net"
IMAGE, DOCUMENT = 1, 9


@pytest.fixture
def media_folder(tmp_path):
    docs = tmp_path / "Media" / "WhatsApp Documents"
    docs.mkdir(parents=True)
    (docs / "contract.pdf").write_bytes(b"%PDF")
    (tmp_path / "Media" / "photo.jpg").write_bytes(b"JPEG")
    return tmp_path


def _process(media_folder, message_type, data, file_path, mime_type, caption=None):
    message = Message(from_me=False, timestamp=1700000000, time=1700000000, key_id=1,
                      message_type=message_type)
    message.data = data
    message.caption = caption
    collection = ChatCollection()
    chat = collection.add_chat(CHAT, ChatStore(Device.ANDROID))
    chat.add_message(1, message)
    content = {"key_remote_jid": CHAT, "message_row_id": 1, "file_path": file_path,
               "mime_type": mime_type, "thumbnail": None, "file_hash": None}
    _process_single_media(collection, content, str(media_folder), MimeTypes(), False)
    return message, chat


def test_document_title_becomes_its_name(media_folder):
    message, _ = _process(media_folder, DOCUMENT, "Signed lease contract 2023",
                          "Media/WhatsApp Documents/contract.pdf", "application/pdf", caption="Please sign")
    assert message.file_name == "Signed lease contract 2023"
    assert message.data.endswith("contract.pdf")
    assert message.caption == "Please sign"


def test_document_without_title_uses_the_file_name(media_folder):
    message, _ = _process(media_folder, DOCUMENT, None,
                          "Media/WhatsApp Documents/contract.pdf", "application/pdf")
    assert message.file_name == "contract.pdf"


def test_missing_document_keeps_its_title(media_folder):
    message, _ = _process(media_folder, DOCUMENT, "Old invoice.pdf",
                          "Media/WhatsApp Documents/gone.pdf", "application/pdf")
    assert message.data == "The media is missing"
    assert message.file_name == "Old invoice.pdf"


def test_name_is_in_json(media_folder):
    message, _ = _process(media_folder, DOCUMENT, "Signed lease contract 2023",
                          "Media/WhatsApp Documents/contract.pdf", "application/pdf")
    assert Message.from_json(message.to_json()).file_name == "Signed lease contract 2023"


def _render(tmp_path, chat):
    out = tmp_path / "page.html"
    rendering(str(out), setup_template(None, True), "Alice", chat.values(), CHAT, None,
              "https://cdn.tailwindcss.com", False, chat, "Chat history with ??")
    return out.read_text(encoding="utf-8")


def test_page_links_the_document_by_its_name(media_folder, tmp_path):
    _, chat = _process(media_folder, DOCUMENT, "Lease <b>2023</b>",
                       "Media/WhatsApp Documents/contract.pdf", "application/pdf", caption="Please sign")
    page = _render(tmp_path, chat)
    # shown as a link (Tailwind's base style takes the colour and underline from every link)
    assert 'class="block text-[#027eb5] underline break-words font-medium" dir="auto">Lease &lt;b&gt;2023&lt;/b&gt;</a>' in page
    assert "contract.pdf\" class=" in page
    # the template's sentence stays; only the link text changes from "here" to the document's name
    assert "The file cannot be displayed here, however it should be located at</span>" in page
    assert "Please sign" in page


def test_page_names_a_missing_document(media_folder, tmp_path):
    _, chat = _process(media_folder, DOCUMENT, "Old invoice.pdf",
                       "Media/WhatsApp Documents/gone.pdf", "application/pdf")
    page = _render(tmp_path, chat)
    assert "The media is missing: Old invoice.pdf" in page


def test_message_without_a_name_keeps_here(tmp_path):
    message = Message(from_me=False, timestamp=1700000000, time=1700000000, key_id=1, message_type=DOCUMENT)
    message.media, message.mime, message.data = True, "application/pdf", "Media/x.pdf"
    chat = ChatStore(Device.ANDROID)
    chat.add_message(1, message)
    page = _render(tmp_path, chat)
    assert 'font-medium" dir="auto">here</a>' in page


def test_document_shows_its_type_and_size(media_folder, tmp_path):
    message, chat = _process(media_folder, DOCUMENT, "Signed lease contract 2023",
                             "Media/WhatsApp Documents/contract.pdf", "application/pdf", caption="Please sign")
    assert (message.file_size, message.file_type) == (4, "PDF")
    page = _render(tmp_path, chat)
    # an inset box inside the bubble, like WhatsApp: the sentence, the name, then type and size
    assert 'class="bg-black/5 rounded-md p-2"' in page
    assert ">PDF \u00b7 4 B</span>" in page
    # the caption stays outside the box, as the message text
    assert page.index("4 B</span>") < page.index("Please sign")


def test_missing_document_has_no_size(media_folder):
    message, _ = _process(media_folder, DOCUMENT, "Old invoice.pdf",
                          "Media/WhatsApp Documents/gone.pdf", "application/pdf")
    assert message.file_size is None and message.file_type is None


def test_document_link_with_absolute_media_folder_is_a_file_url(media_folder, tmp_path):
    # With an absolute -m, message.data is a file: URL (f56f9ea); the link must not prefix it with "./"
    _, chat = _process(media_folder, DOCUMENT, "Lease", "Media/WhatsApp Documents/contract.pdf", "application/pdf")
    page = _render(tmp_path, chat)
    expected = (media_folder / "Media" / "WhatsApp Documents" / "contract.pdf").as_uri()
    assert f'<a href="{expected}"' in page
    assert 'href="./file:' not in page
