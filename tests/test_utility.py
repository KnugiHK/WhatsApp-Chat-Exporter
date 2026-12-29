import logging
import os
import base64
import hashlib
import pytest
import random
import string
import subprocess
import sys
import time
import jinja2
from markupsafe import Markup
from unittest.mock import patch, mock_open, MagicMock
from Whatsapp_Chat_Exporter import utility
from Whatsapp_Chat_Exporter.utility import *
from Whatsapp_Chat_Exporter.sanitizer import sanitize_except


def test_convert_time_unit():
    assert convert_time_unit(0) == "less than a second"
    assert convert_time_unit(1) == "a second"
    assert convert_time_unit(10) == "10 seconds"
    assert convert_time_unit(60) == "1 minute"
    assert convert_time_unit(61) == "1 minute 1 second"
    assert convert_time_unit(122) == "2 minutes 2 seconds"
    assert convert_time_unit(3600) == "1 hour"
    assert convert_time_unit(3661) == "1 hour 1 minute 1 second"
    assert convert_time_unit(3720) == "1 hour 2 minutes"
    assert convert_time_unit(3660) == "1 hour 1 minute"
    assert convert_time_unit(7263) == "2 hours 1 minute 3 seconds"
    assert convert_time_unit(86400) == "1 day"
    assert convert_time_unit(86461) == "1 day 1 minute 1 second"
    assert convert_time_unit(172805) == "2 days 5 seconds"


class TestBytesToReadable:
    assert bytes_to_readable(0) == "0 B"
    assert bytes_to_readable(500) == "500 B"
    assert bytes_to_readable(1024) == "1.0 KB"
    assert bytes_to_readable(2048) == "2.0 KB"
    assert bytes_to_readable(1536) == "1.5 KB"
    assert bytes_to_readable(1024**2) == "1.0 MB"
    assert bytes_to_readable(5 * 1024**2) == "5.0 MB"
    assert bytes_to_readable(1024**3) == "1.0 GB"
    assert bytes_to_readable(1024**4) == "1.0 TB"
    assert bytes_to_readable(1024**5) == "1.0 PB"
    assert bytes_to_readable(1024**6) == "1.0 EB"
    assert bytes_to_readable(1024**7) == "1.0 ZB"
    assert bytes_to_readable(1024**8) == "1.0 YB"


class TestReadableToBytes:
    def test_conversion(self):
        assert readable_to_bytes("0B") == 0
        assert readable_to_bytes("100B") == 100
        assert readable_to_bytes("50 B") == 50
        assert readable_to_bytes("1KB") == 1024
        assert readable_to_bytes("2.5 KB") == 2560
        assert readable_to_bytes("2.0 KB") == 2048
        assert readable_to_bytes("1MB") == 1024**2
        assert readable_to_bytes("0.5 MB") == 524288
        assert readable_to_bytes("1. MB") == 1048576
        assert readable_to_bytes("1GB") == 1024**3
        assert readable_to_bytes("1.GB") == 1024**3
        assert readable_to_bytes("1TB") == 1024**4
        assert readable_to_bytes("1PB") == 1024**5
        assert readable_to_bytes("1EB") == 1024**6
        assert readable_to_bytes("1ZB") == 1024**7
        assert readable_to_bytes("1YB") == 1024**8

    def test_case_insensitivity(self):
        assert readable_to_bytes("1kb") == 1024
        assert readable_to_bytes("2mB") == 2 * 1024**2

    def test_whitespace(self):
        assert readable_to_bytes(" 10 KB ") == 10 * 1024
        assert readable_to_bytes(" 1 MB") == 1024**2

    def test_invalid_unit(self):
        with pytest.raises(ValueError, match="Invalid size format for size_str"):
            readable_to_bytes("100X")
            readable_to_bytes("A100")
            readable_to_bytes("100$$$$$")

    def test_invalid_number(self):
        with pytest.raises(ValueError, match="Invalid size format for size_str"):
            readable_to_bytes("ABC KB")

    def test_missing_unit(self):
        assert readable_to_bytes("100") == 100


class TestSanitizeExcept:
    def test_no_tags(self):
        html = "This is plain text."
        assert sanitize_except(html) == Markup("This is plain text.")

    def test_allowed_br_tag(self):
        html = "Line 1<br>Line 2"
        assert sanitize_except(html) == Markup("Line 1<br>Line 2")
        html = "<br/>Line"
        assert sanitize_except(html) == Markup("<br>Line")
        html = "Line<br />"
        assert sanitize_except(html) == Markup("Line<br>")

    def test_mixed_tags(self):
        html = "<b>Bold</b><br><i>Italic</i><img src='evil.gif'><script>alert('XSS')</script>"
        assert sanitize_except(html) == Markup(
            '&lt;b&gt;Bold&lt;/b&gt;<br>&lt;i&gt;Italic&lt;/i&gt;&lt;img src=&#39;evil.gif&#39;&gt;&lt;script&gt;alert(&#39;XSS&#39;)&lt;/script&gt;')

    def test_attribute_stripping(self):
        html = "<br class='someclass'>"
        assert sanitize_except(html) == Markup("&lt;br class=&#39;someclass&#39;&gt;")

    def test_advanced_sanitize_with_attributes_and_urls(self):
        # The configuration you provided
        kwargs = {
            "tags": {"br", "a"},
            "attributes": {"a": {"href"}},
            "url_schemes": {"http", "https", "mailto"}
        }

        # 1. Allowed tag with allowed attribute and allowed scheme
        html = "<a href='https://example.com'>Link</a>"
        # The parser formats safe attributes with double quotes
        assert sanitize_except(html, **kwargs) == Markup('<a href="https://example.com">Link</a>')

        # 2. Allowed tag with another allowed scheme (mailto)
        html = "<a href='mailto:test@example.com'>Email</a>"
        assert sanitize_except(html, **kwargs) == Markup('<a href="mailto:test@example.com">Email</a>')

        # 3. Relative URL (empty scheme), which should be allowed
        html = "<a href='/about-us'>About</a>"
        assert sanitize_except(html, **kwargs) == Markup('<a href="/about-us">About</a>')

        # 4. Disallowed URL scheme (javascript:) -> Should escape the entire tag
        html = "<a href='javascript:alert(1)'>Hack</a>"
        assert sanitize_except(html, **kwargs) == Markup("&lt;a href=&#39;javascript:alert(1)&#39;&gt;Hack&lt;/a&gt;")

        # 5. Disallowed URL scheme (data:) -> Should escape the entire tag
        html = "<a href='data:text/html,<script>alert(1)</script>'>Hack</a>"
        assert sanitize_except(html, **kwargs) == Markup("&lt;a href=&#39;data:text/html,&lt;script&gt;alert(1)&lt;/script&gt;&#39;&gt;Hack&lt;/a&gt;")

        # 6. Allowed tag but contains a disallowed attribute (e.g., class, onclick) -> Should escape
        html = "<a href='https://example.com' class='btn'>Link</a>"
        assert sanitize_except(html, **kwargs) == Markup("&lt;a href=&#39;https://example.com&#39; class=&#39;btn&#39;&gt;Link&lt;/a&gt;")

        html = "<a href='https://example.com' onclick='stealCookies()'>Link</a>"
        assert sanitize_except(html, **kwargs) == Markup("&lt;a href=&#39;https://example.com&#39; onclick=&#39;stealCookies()&#39;&gt;Link&lt;/a&gt;")

        # 7. Allowed tag with no attributes -> Should be fine
        html = "<a>Empty</a>"
        assert sanitize_except(html, **kwargs) == Markup("<a>Empty</a>")
        
        # 8. <br> tag should still work fine within this config
        html = "Line 1<br>Line 2"
        assert sanitize_except(html, **kwargs) == Markup("Line 1<br>Line 2")

    def test_none_and_empty_fast_path(self):
        assert sanitize_except(None) == Markup("")
        assert sanitize_except("") == Markup("")
        assert sanitize_except(Markup("")) == Markup("")

    def test_plain_text_with_quotes_and_gt_escaped(self):
        # No '<' or '&', but still contains chars escaped by handle_data()
        assert sanitize_except("5 > 3 and 'hi' \"bye\"") == Markup("5 &gt; 3 and &#39;hi&#39; &#34;bye&#34;")
        assert sanitize_except(Markup("5 > 3 and 'hi'")) == Markup("5 > 3 and 'hi'")

    def test_entities_charrefs_comments_and_nested_tags(self):
        assert sanitize_except("a &amp; b &lt;c&gt; &#39;d&#39; &#x27;e&#x27;") == Markup(
            "a &amp; b &lt;c&gt; &#39;d&#39; &#x27;e&#x27;"
        )
        assert sanitize_except("<!-- secret --><script>alert(1)</script>") == Markup(
            "&lt;!-- secret --&gt;&lt;script&gt;alert(1)&lt;/script&gt;"
        )
        assert sanitize_except("<b><b>nested</b></b>", tags=("b",)) == Markup(
            "<b><b>nested</b></b>"
        )
        assert sanitize_except("<b>unclosed") == Markup("&lt;b&gt;unclosed")
        # Calling again with a reusable parser must not leak active_allowed_tags or parts
        assert sanitize_except("</b>orphan") == Markup("&lt;/b&gt;orphan")
        assert sanitize_except("<b>ok</b>", tags=("b",)) == Markup("<b>ok</b>")

    def test_markup_and_str_cache_keys_do_not_collide(self):
        from Whatsapp_Chat_Exporter import sanitizer
        sanitizer._sanitize_default_cached.cache_clear()

        payload = "it's <script>alert(1)</script>"
        res_str = sanitize_except(payload)
        res_markup = sanitize_except(Markup(payload))
        assert res_str == Markup("it&#39;s &lt;script&gt;alert(1)&lt;/script&gt;")
        assert res_markup == Markup("it's &lt;script&gt;alert(1)&lt;/script&gt;")

        # Oversized strings bypass cache to keep memory bounded
        before = sanitizer._sanitize_default_cached.cache_info().currsize
        long_html = "a<br>" + ("x" * (sanitizer._SANITIZE_CACHE_MAX_LEN + 50))
        assert sanitize_except(long_html) == Markup(long_html)
        assert sanitizer._sanitize_default_cached.cache_info().currsize == before

class TestCachedUrlize:
    def _render_both(self, value, expr="value | urlize(none, true, '_blank')", autoescape=True):
        default_env = jinja2.Environment(autoescape=autoescape)
        cached_env = jinja2.Environment(autoescape=autoescape)
        cached_env.filters["urlize"] = utility.cached_urlize
        expected = default_env.from_string("{{ " + expr + " }}").render(value=value)
        actual = cached_env.from_string("{{ " + expr + " }}").render(value=value)
        return actual, expected

    @pytest.mark.parametrize("text", [
        "",
        "plain text without any links",
        "no dots or at signs here!",
        "Check https://example.com/path?a=1&b=2 today",
        "Visit http://example.org and www.example.net.",
        "Local service http://localhost:8080/health",
        "IPv4 http://127.0.0.1:5000/test",
        "IPv6 http://[::1]:8000/",
        "Email me at user@example.com please",
        "Click mailto:user@example.com",
        "Not an email @foo@bar or a:b@c.com",
        "Plain domain example.com works",
        "Paren (https://example.com/a(b)) done",
        "<script>alert('xss')</script>",
        "Visit https://example.com <script>alert(1)</script>",
        "5 < 10 & 10 > 5",
    ])
    def test_parity_with_jinja_urlize_plain_str(self, text):
        actual, expected = self._render_both(text)
        assert actual == expected

    @pytest.mark.parametrize("text", [
        Markup("Line 1<br>Line 2"),
        Markup("Visit https://example.com<br>Line 2"),
        Markup("<b>bold</b> user@example.com"),
        Markup("5 &lt; 10"),
        Markup(""),
    ])
    def test_parity_with_jinja_urlize_markup(self, text):
        actual, expected = self._render_both(text)
        assert actual == expected

    def test_markup_and_str_cache_keys_do_not_collide(self):
        utility._urlize_cached.cache_clear()
        payload = "<b>https://example.com</b>"
        actual_markup, expected_markup = self._render_both(Markup(payload))
        actual_str, expected_str = self._render_both(payload)
        assert actual_markup == expected_markup
        assert actual_str == expected_str
        assert "<b>" in actual_markup
        assert "&lt;b&gt;" in actual_str

    def test_autoescape_false_and_extra_schemes(self):
        actual, expected = self._render_both(
            "Check ftp://example.com/file and <tag>",
            expr="value | urlize(none, true, '_blank', extra_schemes=['ftp://'])",
            autoescape=True,
        )
        assert actual == expected

        actual_no_esc, expected_no_esc = self._render_both(
            "Plain text",
            autoescape=False,
        )
        assert actual_no_esc == expected_no_esc

        actual_markup_no_esc, expected_markup_no_esc = self._render_both(
            Markup("Line 1<br>Line 2"),
            autoescape=False,
        )
        assert actual_markup_no_esc == expected_markup_no_esc

    def test_trim_url_limit_and_oversized_string_not_cached(self):
        utility._urlize_cached.cache_clear()
        short_url = "https://example.com/some/very/long/path"
        actual, expected = self._render_both(
            short_url,
            expr="value | urlize(20, true, '_blank')",
        )
        assert actual == expected
        assert utility._urlize_cached.cache_info().currsize == 1

        long_text = "https://example.com/" + ("a" * (utility._URLIZE_CACHE_MAX_LEN + 50))
        actual_long, expected_long = self._render_both(long_text)
        assert actual_long == expected_long
        # Oversized strings bypass the cache to keep memory bounded
        assert utility._urlize_cached.cache_info().currsize == 1


class TestDetermineDay:
    def test_same_day(self):
        timestamp1 = 1678838400  # March 15, 2023 00:00:00 GMT
        timestamp2 = 1678881600  # March 15, 2023 12:00:00 GMT
        assert determine_day(timestamp1, timestamp2) is None

    def test_different_day(self):
        timestamp1 = 1678886400  # March 15, 2023 00:00:00 GMT
        timestamp2 = 1678972800  # March 16, 2023 00:00:00 GMT
        assert determine_day(timestamp1, timestamp2) == datetime(2023, 3, 16).date()

    def test_crossing_month(self):
        timestamp1 = 1680220800  # March 31, 2023 00:00:00 GMT
        timestamp2 = 1680307200  # April 1, 2023 00:00:00 GMT
        assert determine_day(timestamp1, timestamp2) == datetime(2023, 4, 1).date()

    def test_crossing_year(self):
        timestamp1 = 1703980800  # December 31, 2023 00:00:00 GMT
        timestamp2 = 1704067200  # January 1, 2024 00:00:00 GMT
        assert determine_day(timestamp1, timestamp2) == datetime(2024, 1, 1).date()

    @pytest.mark.parametrize("last, current", [
        # Millisecond-scale values are out of fromtimestamp's range everywhere
        (1678886400, 1678886400000),
        (1678886400000, 1678886400),
    ])
    def test_out_of_range_timestamps_show_no_separator(self, last, current):
        assert determine_day(last, current) is None

    def test_epoch_timestamp_starts_a_new_day(self):
        # The clamp used for iOS placeholder rows (#19/#75) renders as the Unix epoch.
        assert determine_day(0, 1678886400) == datetime.fromtimestamp(1678886400).date()

    @pytest.mark.parametrize("last, current", [
        (1678886400, -2064145),  # #19: APPLE_TIME + ZMESSAGEDATE for a placeholder row
        (-2064145, 1678886400),
        (-2064145, -2064145),
    ])
    def test_negative_timestamps_show_no_separator_on_windows(self, last, current):
        # On Windows, datetime.fromtimestamp raises OSError 22 for negative values.
        with patch("Whatsapp_Chat_Exporter.utility.datetime") as mock_datetime:
            mock_datetime.fromtimestamp.side_effect = OSError(22, "Invalid argument")
            assert determine_day(last, current) is None


class TestGetFileName:
    def test_valid_contact_phone_number_no_chat_name(self):
        chat = ChatStore(Device.ANDROID, name=None)
        filename, name = get_file_name("1234567890@s.whatsapp.net", chat)
        assert filename == "1234567890"
        assert name == "1234567890"

    def test_valid_contact_phone_number_with_chat_name(self):
        chat = ChatStore(Device.IOS, name="My Chat Group")
        filename, name = get_file_name("1234567890@s.whatsapp.net", chat)
        assert filename == "1234567890-My-Chat-Group"
        assert name == "My Chat Group"

    def test_valid_contact_exported_chat(self):
        chat = ChatStore(Device.ANDROID, name="Testing")
        filename, name = get_file_name("ExportedChat", chat)
        assert filename == "ExportedChat-Testing"
        assert name == "Testing"

    def test_valid_contact_special_ids(self):
        chat = ChatStore(Device.ANDROID, name="Special Chat")
        filename_000, name_000 = get_file_name("000000000000000", chat)
        assert filename_000 == "000000000000000-Special-Chat"
        assert name_000 == "Special Chat"
        filename_001, name_001 = get_file_name("000000000000001", chat)
        assert filename_001 == "000000000000001-Special-Chat"
        assert name_001 == "Special Chat"

    def test_unexpected_contact_format(self):
        chat = ChatStore(Device.ANDROID, name="Some Chat")
        with pytest.raises(ValueError, match="Unexpected contact format: invalid-contact"):
            get_file_name("invalid-contact", chat)

    def test_contact_with_hyphen_and_chat_name(self):
        chat = ChatStore(Device.ANDROID, name="Another Chat")
        filename, name = get_file_name("123-456-7890@g.us", chat)
        assert filename == "Another-Chat"
        assert name == "Another Chat"

    def test_contact_with_hyphen_no_chat_name(self):
        chat = ChatStore(Device.ANDROID, name=None)
        filename, name = get_file_name("123-456-7890@g.us", chat)
        assert filename == "123-456-7890"
        assert name == "123-456-7890"


class TestGetCondForEmpty:
    def test_enable_true(self):
        condition = get_cond_for_empty(True, "c.jid", "c.broadcast")
        assert condition == "AND (chat.hidden=0 OR c.jid='status@broadcast' OR c.broadcast>0)"

    def test_enable_false(self):
        condition = get_cond_for_empty(False, "other_jid", "other_broadcast")
        assert condition == ""


class TestGetChatCondition:
    ...


class TestGetStatusLocation:
    @patch('os.path.isdir')
    @patch('os.path.isfile')
    @patch('os.mkdir')
    @patch('urllib.request.urlopen')
    @patch('builtins.open', new_callable=mock_open)
    def test_offline_static_set(self, mock_open_file, mock_urlopen, mock_mkdir, mock_isfile, mock_isdir):
        mock_isdir.return_value = False
        mock_isfile.return_value = False
        mock_response = MagicMock()
        mock_response.read.return_value = b'W3.CSS Content'
        mock_urlopen.return_value.__enter__.return_value = mock_response
        output_folder = "output_folder"
        offline_static = "offline_static"

        result = get_status_location(output_folder, offline_static)

        assert result == os.path.join(offline_static, "w3.css")
        mock_mkdir.assert_called_once_with(os.path.join(output_folder, offline_static))
        request = mock_urlopen.call_args.args[0]
        assert request.full_url == "https://www.w3schools.com/w3css/4/w3.css"
        assert request.get_header("User-agent").startswith("WhatsApp-Chat-Exporter")
        mock_open_file.assert_called_once_with(os.path.join(output_folder, offline_static, "w3.css"), "wb")
        mock_open_file().write.assert_called_once_with(b'W3.CSS Content')

    def test_offline_static_not_set(self):
        result = get_status_location("output_folder", "")
        assert result == "https://www.w3schools.com/w3css/4/w3.css"


class TestGetTailwindLocation:
    @patch('os.path.isdir')
    @patch('os.path.isfile')
    @patch('os.mkdir')
    @patch('urllib.request.urlopen')
    @patch('builtins.open', new_callable=mock_open)
    def test_offline_static_set(
        self, mock_open_file, mock_urlopen, mock_mkdir, mock_isfile, mock_isdir, monkeypatch
    ):
        mock_isdir.return_value = False
        mock_isfile.return_value = False
        mock_response = MagicMock()
        content = b'Tailwind CSS Content'
        mock_response.read.return_value = content
        mock_urlopen.return_value.__enter__.return_value = mock_response
        checksum = "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode("ascii")
        monkeypatch.setattr(utility, "_TAILWIND_SHA512", checksum)
        output_folder = "output_folder"
        offline_static = "offline_static"

        result = get_tailwind_location(output_folder, offline_static)

        assert result == os.path.join(offline_static, "tailwindcss.js")
        mock_mkdir.assert_called_once_with(os.path.join(output_folder, offline_static))
        mock_urlopen.assert_called_once()
        request = mock_urlopen.call_args.args[0]
        assert request.full_url == (
            "https://cdnjs.cloudflare.com/ajax/libs/tailwindcss-browser/4.3.5/index.global.min.js"
        )
        assert request.get_header("User-agent").startswith("WhatsApp-Chat-Exporter")
        mock_open_file.assert_called_once_with(
            os.path.join(output_folder, offline_static, "tailwindcss.js"), "wb"
        )
        mock_open_file().write.assert_called_once_with(b'Tailwind CSS Content')

    def test_offline_static_not_set(self):
        result = get_tailwind_location("output_folder", "")
        assert result == "https://cdnjs.cloudflare.com/ajax/libs/tailwindcss-browser/4.3.5/index.global.min.js"

    @patch('urllib.request.urlopen')
    def test_embed_css_returns_verified_content_without_creating_a_file(
        self, mock_urlopen, monkeypatch
    ):
        content = b"window.tailwindReady = true;"
        mock_response = MagicMock()
        mock_response.read.return_value = content
        mock_urlopen.return_value.__enter__.return_value = mock_response
        checksum = "sha512-" + base64.b64encode(
            hashlib.sha512(content).digest()
        ).decode("ascii")
        monkeypatch.setattr(utility, "_TAILWIND_SHA512", checksum)

        result = get_tailwind_location(
            "output_folder", "offline_static", embed_css=True
        )

        assert isinstance(result, Markup)
        assert result == f"<script>{content.decode('utf-8')}</script>"
        mock_urlopen.assert_called_once()
        assert mock_urlopen.call_args.args[0].full_url == utility._TAILWIND_URL

    @patch('os.path.isdir')
    @patch('os.path.isfile')
    @patch('os.mkdir')
    @patch('urllib.request.urlopen')
    @patch('builtins.open', new_callable=mock_open)
    def test_checksum_mismatch_aborts_before_writing(
        self, mock_open_file, mock_urlopen, mock_mkdir, mock_isfile, mock_isdir
    ):
        mock_isdir.return_value = False
        mock_isfile.return_value = False
        mock_response = MagicMock()
        mock_response.read.return_value = b'Unexpected Tailwind content'
        mock_urlopen.return_value.__enter__.return_value = mock_response

        with pytest.raises(ValueError, match="Tailwind CSS checksum mismatch"):
            get_tailwind_location("output_folder", "offline_static")

        mock_open_file.assert_not_called()

    @patch('os.path.isdir')
    @patch('os.path.isfile')
    @patch('urllib.request.urlopen')
    @patch('builtins.open', new_callable=mock_open, read_data=b'Unexpected cached content')
    def test_cached_checksum_mismatch_aborts(
        self, mock_open_file, mock_urlopen, mock_isfile, mock_isdir
    ):
        mock_isdir.return_value = True
        mock_isfile.return_value = True

        with pytest.raises(ValueError, match="Tailwind CSS checksum mismatch"):
            get_tailwind_location("output_folder", "offline_static")

        mock_urlopen.assert_not_called()


class TestSafeName:
    def generate_random_string(length=50):
        random.seed(10)
        return ''.join(random.choice(string.ascii_letters + string.digits + "äöüß") for _ in range(length))

    safe_name_test_cases = [
        ("This is a test string", "This-is-a-test-string"),
        ("This is a test string with special characters!@#$%^&*()",
         "This-is-a-test-string-with-special-characters"),
        ("This is a test string with numbers 1234567890", "This-is-a-test-string-with-numbers-1234567890"),
        ("This is a test string with mixed case ThisIsATestString",
         "This-is-a-test-string-with-mixed-case-ThisIsATestString"),
        ("This is a test string with extra spaces \u00A0 \u00A0 \u00A0 ThisIsATestString",
         "This-is-a-test-string-with-extra-spaces-ThisIsATestString"),
        ("This is a test string with unicode characters äöüß",
         "This-is-a-test-string-with-unicode-characters-äöüß"),
        ("這是一個包含中文的測試字符串", "這是一個包含中文的測試字符串"),  # Chinese characters, should stay as is
        (
            f"This is a test string with long length {generate_random_string(1000)}",
            f"This-is-a-test-string-with-long-length-{generate_random_string(1000)}",
        ),
        ("", ""),  # Empty string
        (" ", ""),  # String with only space
        ("---", "---"),  # String with only hyphens
        ("___", "___"),  # String with only underscores
        ("a" * 100, "a" * 100),  # Long string with single character
        ("a-b-c-d-e", "a-b-c-d-e"),  # String with hyphen
        ("a_b_c_d_e", "a_b_c_d_e"),  # String with underscore
        ("a b c d e", "a-b-c-d-e"),  # String with spaces
        ("test.com/path/to/resource?param1=value1&param2=value2",
         "test.compathtoresourceparam1value1param2value2"),  # Test with URL
        ("filename.txt", "filename.txt"),  # Test with filename
        ("Αυτή είναι μια δοκιμαστική συμβολοσειρά με ελληνικούς χαρακτήρες.",
         "Αυτή-είναι-μια-δοκιμαστική-συμβολοσειρά-με-ελληνικούς-χαρακτήρες."),  # Greek characters
        ("This is a test with комбинированные знаки ̆ example",
         "This-is-a-test-with-комбинированные-знаки-example")  # Mixed with unicode
    ]

    @pytest.mark.parametrize("input_text, expected_output", safe_name_test_cases)
    def test_safe_name(self, input_text, expected_output):
        result = safe_name(input_text)
        assert result == expected_output


class TestGetChatCondition:
    def test_no_filter(self):
        """Test when filter is None"""
        result = get_chat_condition(None, True, ["column1", "column2"])
        assert result == ""
        
        result = get_chat_condition(None, False, ["column1"])
        assert result == ""

    def test_include_single_chat_single_column(self):
        """Test including a single chat with single column"""
        result = get_chat_condition(["1234567890"], True, ["phone"])
        assert result == "AND ( phone LIKE '%1234567890%')"

    def test_include_multiple_chats_single_column(self):
        """Test including multiple chats with single column"""
        result = get_chat_condition(["1234567890", "0987654321"], True, ["phone"])
        assert result == "AND ( phone LIKE '%1234567890%' OR phone LIKE '%0987654321%')"

    def test_exclude_single_chat_single_column(self):
        """Test excluding a single chat with single column"""
        result = get_chat_condition(["1234567890"], False, ["phone"])
        assert result == "AND ( phone NOT LIKE '%1234567890%')"

    def test_exclude_multiple_chats_single_column(self):
        """Test excluding multiple chats with single column"""
        result = get_chat_condition(["1234567890", "0987654321"], False, ["phone"])
        assert result == "AND ( phone NOT LIKE '%1234567890%' AND phone NOT LIKE '%0987654321%')"

    def test_include_with_jid_android(self):
        """Test including chats with JID for Android platform"""
        result = get_chat_condition(["1234567890"], True, ["phone", "name"], "jid", "android")
        assert result == "AND ( phone LIKE '%1234567890%' OR (name LIKE '%1234567890%' AND jid.type == 1))"

    def test_include_with_jid_ios(self):
        """Test including chats with JID for iOS platform"""
        result = get_chat_condition(["1234567890"], True, ["phone", "name"], "jid", "ios")
        assert result == "AND ( phone LIKE '%1234567890%' OR (name LIKE '%1234567890%' AND jid IS NOT NULL))"

    def test_exclude_with_jid_android(self):
        """Test excluding chats with JID for Android platform"""
        result = get_chat_condition(["1234567890"], False, ["phone", "name"], "jid", "android")
        assert result == "AND ( phone NOT LIKE '%1234567890%' AND IFNULL(name, '') NOT LIKE '%1234567890%')"

    def test_exclude_with_jid_ios(self):
        """Test excluding chats with JID for iOS platform"""
        result = get_chat_condition(["1234567890"], False, ["phone", "name"], "jid", "ios")
        assert result == "AND ( phone NOT LIKE '%1234567890%' AND IFNULL(name, '') NOT LIKE '%1234567890%')"

    def test_multiple_chats_with_jid_android(self):
        """Test multiple chats with JID for Android platform"""
        result = get_chat_condition(["1234567890", "0987654321"], True, ["phone", "name"], "jid", "android")
        expected = "AND ( phone LIKE '%1234567890%' OR (name LIKE '%1234567890%' AND jid.type == 1) OR phone LIKE '%0987654321%' OR (name LIKE '%0987654321%' AND jid.type == 1))"
        assert result == expected

    def test_multiple_chats_exclude_with_jid_android(self):
        """Test excluding multiple chats with JID for Android platform"""
        result = get_chat_condition(["1234567890", "0987654321"], False, ["phone", "name"], "jid", "android")
        expected = "AND ( phone NOT LIKE '%1234567890%' AND IFNULL(name, '') NOT LIKE '%1234567890%' AND phone NOT LIKE '%0987654321%' AND IFNULL(name, '') NOT LIKE '%0987654321%')"
        assert result == expected

    def test_invalid_column_count_with_jid(self):
        """Test error when column count is less than 2 but jid is provided"""
        with pytest.raises(ValueError, match="There must be at least two elements in argument columns if jid is not None"):
            get_chat_condition(["1234567890"], True, ["phone"], "jid", "android")

    def test_unsupported_platform(self):
        """Test error when unsupported platform is provided"""
        with pytest.raises(ValueError, match="Only android and ios are supported for argument platform if jid is not None"):
            get_chat_condition(["1234567890"], True, ["phone", "name"], "jid", "windows")

    def test_empty_filter_list(self):
        """Test with empty filter list"""
        result = get_chat_condition([], True, ["phone"])
        assert result == ""
        
        result = get_chat_condition([], False, ["phone"])
        assert result == ""

    def test_filter_with_empty_strings(self):
        """Test with filter containing empty strings"""
        result = get_chat_condition(["", "1234567890"], True, ["phone"])
        assert result == "AND ( phone LIKE '%%' OR phone LIKE '%1234567890%')"
        
        result = get_chat_condition([""], True, ["phone"])
        assert result == "AND ( phone LIKE '%%')"

    def test_special_characters_in_filter(self):
        """Test with special characters in filter values"""
        result = get_chat_condition(["test@example.com"], True, ["email"])
        assert result == "AND ( email LIKE '%test@example.com%')"

        result = get_chat_condition(["user-name"], True, ["username"])
        assert result == "AND ( username LIKE '%user-name%')"

    def test_include_group_only_android(self):
        """Test a group-only entry with the Android platform"""
        result = get_chat_condition(
            [("987654321-987654321", True)], True, ["phone", "name"], "jid", "android")
        assert result == "AND ( (phone LIKE '%987654321-987654321%' AND jid.type == 1))"

    def test_include_group_only_ios(self):
        """Test a group-only entry with the iOS platform"""
        result = get_chat_condition(
            [("chat123456789012345678", True)], True, ["phone", "name"], "jid", "ios")
        assert result == "AND ( (phone LIKE '%chat123456789012345678%' AND jid IS NOT NULL))"

    def test_exclude_group_only_android(self):
        """Test excluding with a group-only entry"""
        result = get_chat_condition(
            [("987654321", True)], False, ["phone", "name"], "jid", "android")
        assert result == "AND ( NOT (phone LIKE '%987654321%' AND jid.type == 1))"

    def test_exclude_group_only_ios(self):
        """Test excluding with a group-only entry on iOS"""
        result = get_chat_condition(
            [("chat123456789012345678", True)], False, ["phone", "name"], "jid", "ios")
        assert result == "AND ( NOT (phone LIKE '%chat123456789012345678%' AND jid IS NOT NULL))"

    def test_mixed_phone_and_group_entries_include(self):
        """Test plain and group-only entries combined in an include filter"""
        result = get_chat_condition(
            ["1234567890", ("987654321", True)], True, ["phone", "name"], "jid", "android")
        assert result == ("AND ( phone LIKE '%1234567890%'"
                          " OR (name LIKE '%1234567890%' AND jid.type == 1)"
                          " OR (phone LIKE '%987654321%' AND jid.type == 1))")

    def test_mixed_phone_and_group_entries_exclude(self):
        """Test plain and group-only entries combined in an exclude filter"""
        result = get_chat_condition(
            ["1234567890", ("987654321", True)], False, ["phone", "name"], "jid", "android")
        assert result == ("AND ( phone NOT LIKE '%1234567890%'"
                          " AND IFNULL(name, '') NOT LIKE '%1234567890%'"
                          " AND NOT (phone LIKE '%987654321%' AND jid.type == 1))")

    def test_group_only_entries_skipped_without_group_context(self):
        """Group-only entries must be skipped when the query cannot identify groups"""
        result = get_chat_condition([("987654321", True)], True, ["phone"])
        assert result == ""

        result = get_chat_condition([("987654321", True)], False, ["phone"])
        assert result == ""

    def test_group_only_entries_skipped_among_plain_entries(self):
        """A skipped group-only entry must not corrupt the remaining conditions"""
        result = get_chat_condition(
            [("987654321", True), "1234567890"], True, ["phone"])
        assert result == "AND ( phone LIKE '%1234567890%')"

@pytest.mark.skipif(not hasattr(time, "tzset"), reason="TZ environment variable requires time.tzset")
@pytest.mark.parametrize("tz, expected", [
    ("<-03>3", -3.0),
    ("<+07>-7", 7.0),
    ("UTC", 0.0),
])
def test_current_tz_offset(tz, expected):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from datetime import datetime; print(datetime.now().astimezone().utcoffset().total_seconds() / 3600)",
        ],
        env={**os.environ, "TZ": tz},
        capture_output=True,
        text=True,
        check=True,
    )
    assert float(result.stdout.strip()) == expected


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="TZ environment variable requires time.tzset")
@pytest.mark.parametrize("tz, timezone_offset, expected", [
    ("<-03>3", 0, "2022-12-31T22:30:00"),
    ("<+07>-7", 0, "2023-01-01T08:30:00"),
    ("<-03>3", 7, "2023-01-01T08:30:00"),
])
def test_telegram_json_format_date(monkeypatch, tz, timezone_offset, expected):
    monkeypatch.setenv("TZ", tz)
    time.tzset()
    data = {
        "name": "Test",
        "messages": {
            "1": {
                "timestamp": 1672536600,
                "from_me": True,
                "sender": None,
                "key_id": "A",
                "reply": None,
                "data": "Hello",
            }
        },
    }
    try:
        result = telegram_json_format("1234567890@s.whatsapp.net", data, timezone_offset)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert result["messages"][0]["date"] == expected


def _make_html_file(folder, name, size):
    with open(folder / name, "wb") as f:
        f.truncate(size)


def test_warn_about_large_html_files(tmp_path, caplog):
    _make_html_file(tmp_path, "big.html", LARGE_HTML_SIZE + 1)
    _make_html_file(tmp_path, "small.html", LARGE_HTML_SIZE)
    _make_html_file(tmp_path, "big.txt", LARGE_HTML_SIZE + 1)
    with caplog.at_level(logging.WARNING):
        warn_about_large_html_files(str(tmp_path))
    assert "big.html" in caplog.text
    assert "small.html" not in caplog.text
    assert "big.txt" not in caplog.text
    assert "--size 0" in caplog.text


def test_no_warning_without_large_html_files(tmp_path, caplog):
    _make_html_file(tmp_path, "small.html", 10)
    with caplog.at_level(logging.WARNING):
        warn_about_large_html_files(str(tmp_path))
    assert caplog.text == ""


class TestSanitizePathJoin:
    def test_valid_paths(self, tmp_path):
        base = os.path.abspath(str(tmp_path))

        assert sanitize_path_join(base, "file.txt") == os.path.join(base, "file.txt")
        assert sanitize_path_join(base, "subdir/file.txt") == os.path.join(base, "subdir", "file.txt")
        assert sanitize_path_join(base, "a/b/c/deep_file.json") == os.path.join(base, "a", "b", "c", "deep_file.json")
        assert sanitize_path_join(base, "/leading/slash.txt") == os.path.join(base, "leading", "slash.txt")
        assert sanitize_path_join(base, "///multiple//slashes///file.txt") == os.path.join(base, "multiple", "slashes", "file.txt")
        assert sanitize_path_join(base, r"windows\backslash\path.txt") == os.path.join(base, "windows", "backslash", "path.txt")
        assert sanitize_path_join(base, "mixed/slashes\\file.txt") == os.path.join(base, "mixed", "slashes", "file.txt")
        assert sanitize_path_join(base, "./current/dir/file.txt") == os.path.join(base, "current", "dir", "file.txt")
        assert sanitize_path_join(base, "~user/profile.png") == os.path.join(base, "user", "profile.png")
        assert sanitize_path_join(base, "~/home/file.txt") == os.path.join(base, "home", "file.txt")
        assert sanitize_path_join(base, "~~double_tilde/file.txt") == os.path.join(base, "double_tilde", "file.txt")
        assert sanitize_path_join(base, "file with spaces.txt") == os.path.join(base, "file with spaces.txt")
        assert sanitize_path_join(base, "unicode_文件_🚀.txt") == os.path.join(base, "unicode_文件_🚀.txt")
        assert sanitize_path_join(base, r"\\server\share\file.txt") == os.path.join(base, "server", "share", "file.txt")

    def test_traversal_stripped(self, tmp_path):
        base = os.path.abspath(str(tmp_path))

        assert sanitize_path_join(base, "../outside.txt") == os.path.join(base, "outside.txt")
        assert sanitize_path_join(base, "../../etc/passwd") == os.path.join(base, "etc", "passwd")
        assert sanitize_path_join(base, "subdir/../../escape.txt") == os.path.join(base, "subdir", "escape.txt")
        assert sanitize_path_join(base, r"..\..\windows\system32") == os.path.join(base, "windows", "system32")

    def test_windows_ads_and_drives(self, tmp_path):
        base = os.path.abspath(str(tmp_path))

        # Alternate Data Streams
        assert sanitize_path_join(base, "file.txt::$DATA") == os.path.join(base, "file.txt")
        assert sanitize_path_join(base, "dir/secret.txt:Zone.Identifier") == os.path.join(base, "dir", "secret.txt")
        assert sanitize_path_join(base, "file.txt:stream1:stream2") == os.path.join(base, "file.txt")

        # Drive letters (now works cross-platform)
        assert sanitize_path_join(base, r"C:\Windows\System32\cmd.exe") == os.path.join(base, "Windows", "System32", "cmd.exe")
        assert sanitize_path_join(base, "D:relative.txt") == os.path.join(base, "relative.txt")

        # Combined drive letter + ADS
        assert sanitize_path_join(base, "C:file.txt::$DATA") == os.path.join(base, "file.txt")
        assert sanitize_path_join(base, r"C:\dir\file.txt::$DATA") == os.path.join(base, "dir", "file.txt")

    def test_invalid_paths(self, tmp_path):
        base = os.path.abspath(str(tmp_path))

        assert sanitize_path_join(base, "") is None
        assert sanitize_path_join(base, "/") is None
        assert sanitize_path_join(base, "///") is None
        assert sanitize_path_join(base, "\\") is None
        assert sanitize_path_join(base, ".") is None
        assert sanitize_path_join(base, "..") is None
        assert sanitize_path_join(base, "../..") is None
        assert sanitize_path_join(base, "./../.") is None
        assert sanitize_path_join(base, "~") is None
        assert sanitize_path_join(base, "~~~") is None
        assert sanitize_path_join(base, "~/") is None
        assert sanitize_path_join(base, "C:") is None
        assert sanitize_path_join(base, "C:/") is None
        assert sanitize_path_join(base, "::$DATA") is None
        assert sanitize_path_join(base, "C:::$DATA") is None
        assert sanitize_path_join(base, "dir/::$DATA") is None
        assert sanitize_path_join(base, "file\x00.txt") is None
        assert sanitize_path_join(base, "\x00") is None
        assert sanitize_path_join(base, "dir/\x00/file.txt") is None

    def test_base_trailing_slash(self, tmp_path):
        base = os.path.abspath(str(tmp_path))
        base_with_slash = base + os.sep

        assert sanitize_path_join(base_with_slash, "subdir/file.txt") == os.path.join(base, "subdir", "file.txt")



class TestMediaFolderWarnings:
    def test_valid_folders_pass_silently(self, tmp_path, caplog):
        (tmp_path / "ios" / "Message" / "Media").mkdir(parents=True)
        (tmp_path / "ios-profile-only" / "Media" / "Profile").mkdir(parents=True)
        (tmp_path / "android" / "Media").mkdir(parents=True)
        validate_media_folder(str(tmp_path / "ios"), Device.IOS)
        validate_media_folder(str(tmp_path / "ios-profile-only"), Device.IOS)
        validate_media_folder(str(tmp_path / "android"), Device.ANDROID)
        assert caplog.records == []

    def test_missing_folder_warns(self, tmp_path, caplog):
        validate_media_folder(str(tmp_path / "absent"), Device.ANDROID)
        assert "does not exist" in caplog.text
        assert MEDIA_FOLDER_HINTS[Device.ANDROID] in caplog.text

    def test_ios_message_media_folder_warns(self, tmp_path, caplog):
        # Message/Media itself is the usual wrong --media value for iOS
        media = tmp_path / "Message" / "Media"
        media.mkdir(parents=True)
        validate_media_folder(str(media), Device.IOS)
        assert "has no Message/Media or Media/Profile folder" in caplog.text
        assert MEDIA_FOLDER_HINTS[Device.IOS] in caplog.text

    def test_missing_media_logs_counts(self, caplog):
        log_missing_media(3, 100, "WhatsApp")
        assert "3 of 100 media files were not found" in caplog.text
        assert MEDIA_FOLDER_HINTS[Device.ANDROID] not in caplog.text

    def test_mostly_missing_media_does_not_guess_wrong_folder(self, caplog):
        log_missing_media(60, 100, "WhatsApp")
        assert "60 of 100 media files were not found" in caplog.text
        assert MEDIA_FOLDER_HINTS[Device.IOS] not in caplog.text

    def test_no_missing_media_is_silent(self, caplog):
        log_missing_media(0, 100, "WhatsApp")
        assert caplog.records == []
