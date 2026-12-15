"""Previous/Next of a split chat are relative links that work under <base href="{{ media_base }}">."""
import posixpath
from pathlib import Path

import pytest

from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.utility import _page_link_base

TEMPLATES = Path(android_handler.__file__).parent


@pytest.mark.parametrize("template", ["whatsapp.html", "whatsapp_old.html"])
def test_previous_and_next_links_start_from_the_page_base(template):
    source = (TEMPLATES / template).read_text(encoding="utf-8")
    for name in ("previous", "next"):
        assert f'<a href="{{{{ page_base }}}}{{{{ {name} }}}}" target="_self"' in source


@pytest.mark.parametrize("media_base, expected", [
    ("", ""),
    ("WhatsApp/", "../"),
    ("media/WhatsApp/", "../../"),
    ("./", ""),
])
def test_relative_media_folder(tmp_path, media_base, expected):
    page = tmp_path / "chat-2.html"
    assert _page_link_base(str(page), media_base) == expected


def test_media_folder_outside_the_output_folder(tmp_path):
    out = tmp_path / "Out"
    page = out / "chat-2.html"
    assert _page_link_base(str(page), "../Media/") == "../Out/"


def test_absolute_media_folder_gives_a_relative_link(tmp_path):
    out = tmp_path / "Out"
    media = tmp_path / "Media" / "WhatsApp"
    media_base = f"file:///{media.as_posix().lstrip('/')}/"
    assert _page_link_base(str(out / "chat-2.html"), media_base) == "../../Out/"


@pytest.mark.parametrize("media_base", ["WhatsApp/", "../Media/", "media/WhatsApp/"])
def test_link_reaches_the_next_page(tmp_path, media_base):
    # What the browser does: resolve the link against the base, which is resolved against the page
    out = tmp_path / "Out"
    page = out / "chat-1.html"
    base_dir = posixpath.normpath(posixpath.join(out.as_posix(), media_base))
    link = _page_link_base(str(page), media_base) + "chat-2.html"
    assert not link.startswith(("/", "file:"))
    assert posixpath.normpath(posixpath.join(base_dir, link)) == (out / "chat-2.html").as_posix()
