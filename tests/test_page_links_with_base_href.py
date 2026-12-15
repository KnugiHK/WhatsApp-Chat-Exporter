"""Previous/Next of a split chat keep the bare page name as href, under <base href="{{ media_base }}"> or without it."""

import pytest

from pathlib import Path
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader
from Whatsapp_Chat_Exporter import android_handler


TEMPLATES = Path(android_handler.__file__).parent


@pytest.mark.parametrize("template", ["whatsapp.html", "whatsapp_old.html"])
def test_previous_and_next_links_use_the_bare_page_name(template):
    # The href is the bare page name, with or without -m: the click handler deals with <base href>
    source = (TEMPLATES / template).read_text(encoding="utf-8")
    for name in ("previous", "next"):
        assert f'<a href="{{{{ {name} }}}}" target="_self" class="no-base">' in source


@pytest.mark.parametrize("template", ["whatsapp.html", "whatsapp_old.html"])
def test_non_anchor_no_base_links_navigate_from_the_page(template):
    # With <base href>, a bare href would resolve against the media folder; the click handler
    # navigates against the page instead, without touching the href attribute
    source = (TEMPLATES / template).read_text(encoding="utf-8")
    assert "document.baseURI !== document.URL" in source
    assert "new URL(href, document.URL).href" in source


@pytest.mark.parametrize("template_name", ["whatsapp.html", "whatsapp_old.html"])
@pytest.mark.parametrize("media_base", ["", "WhatsApp/", "file:///tmp/WhatsApp/"])
def test_rendered_previous_next_links(template_name, media_base):
    env = Environment(loader=FileSystemLoader(TEMPLATES))
    template = env.get_template(template_name)
    html = template.render(
        previous="chat-1.html",
        next="chat-3.html",
        media_base=media_base,
        # minimal dummy context required by the template
        name="Test Chat",
        msgs=[],
        my_avatar="",
        their_avatar="",
        use_custom_font=False,
    )
    soup = BeautifulSoup(html, "html.parser")
    for expected_href in ("chat-1.html", "chat-3.html"):
        link = soup.find("a", href=expected_href)
        assert link is not None
        assert "no-base" in link.get("class", [])
