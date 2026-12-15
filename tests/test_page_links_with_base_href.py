"""Previous/Next of a split chat are not resolved against <base href="{{ media_base }}">."""
from pathlib import Path

import pytest

from Whatsapp_Chat_Exporter import android_handler

TEMPLATES = Path(android_handler.__file__).parent


@pytest.mark.parametrize("template", ["whatsapp.html", "whatsapp_old.html"])
def test_previous_and_next_links_are_not_resolved_against_the_base(template):
    # The pages of a split chat sit next to each other, not in the media folder of <base href>
    source = (TEMPLATES / template).read_text(encoding="utf-8")
    for name in ("previous", "next"):
        assert f'<a href="./{{{{ {name} }}}}" target="_self" class="no-base">' in source
    assert "new URL(link.getAttribute('href'), document.URL)" in source
