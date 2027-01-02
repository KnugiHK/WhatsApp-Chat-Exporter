import io
import json
import subprocess
from types import SimpleNamespace
import pytest
from Whatsapp_Chat_Exporter import __main__ as exporter_main
from Whatsapp_Chat_Exporter.__main__ import export_json

import os
import json
import pytest
from unittest.mock import patch, mock_open, MagicMock
from Whatsapp_Chat_Exporter.utility import incremental_merge

import json
import os
import subprocess
import sys
import textwrap

import pytest
from pathlib import Path
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader
from Whatsapp_Chat_Exporter import android_handler


# Export behavior

def test_export_json_writes_relative_path_to_output_directory(tmp_path, monkeypatch):
    """Relative JSON export paths should be resolved against --output."""
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        json="result.json",
        output=str(output),
        json_per_chat=False,
        telegram=False,
        avoid_encoding_json=False,
        pretty_print_json=None,
    )

    export_json(args, {})

    assert (output / "result.json").is_file()
    assert not (tmp_path / "result.json").exists()
    assert json.loads((output / "result.json").read_text()) == {}


def test_export_per_chat_json_writes_to_output_directory(tmp_path, monkeypatch):
    """Per-chat JSON exports should also stay inside --output."""
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        json="result.json",
        output=str(output),
        json_per_chat=True,
        telegram=False,
        avoid_encoding_json=False,
        pretty_print_json=None,
        timezone_offset=0,
    )

    export_json(args, {"123": {"name": "Alice", "messages": {}}})

    assert (output / "result" / "Alice.json").is_file()
    assert not (tmp_path / "result" / "Alice.json").exists()


@pytest.mark.parametrize(
    "chat_names",
    [
        ("Same Chat", "Same Chat"),
        ("Same Chat", "same chat"),
        ("Same Chat!", "Same Chat?"),  # collide only after sanitising
    ],
)
def test_export_per_chat_json_keeps_chats_with_colliding_names(
    tmp_path, monkeypatch, chat_names
):
    """Two chats with the same name must not overwrite each other's JSON file."""
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        json="result.json",
        output=str(output),
        json_per_chat=True,
        telegram=False,
        avoid_encoding_json=False,
        pretty_print_json=None,
        timezone_offset=0,
    )

    export_json(args, {
        "123-1@g.us": {"name": chat_names[0], "messages": {}},
        "456-2@g.us": {"name": chat_names[1], "messages": {}},
    })

    files = list((output / "result").glob("*.json"))
    assert len(files) == 2
    exported = set()
    for path in files:
        exported.update(json.loads(path.read_text()))
    assert exported == {"123-1@g.us", "456-2@g.us"}
    # the second chat is told apart by its id, not by export order
    assert any("456-2" in path.name for path in files)


@pytest.fixture
def command_runner():
    """
    A pytest fixture to simplify running commands.  This is a helper
    function that you can use in multiple tests.
    """
    def _run_command(command_list, check=True):
        """
        Runs a command and returns the result.

        Args:
            command_list (list): A list of strings representing the command
                and its arguments (e.g., ["python", "my_script.py", "arg1"]).
            check (bool, optional):  If True, raise an exception if the
                command returns a non-zero exit code.  Defaults to True.

        Returns:
            subprocess.CompletedProcess: The result of the command.
        """
        return subprocess.run(
            command_list,
            capture_output=True,
            text=True,
            check=check,
        )
    return _run_command


def test_sanity_check(command_runner):
    """
    This is a basic sanity check to make sure all modules can be imported
    This runs the exporter without any arguments.  It should fail with a 
    message about missing arguments.
    """
    result = command_runner(["wtsexporter"], False)
    expected_stderr = "You must define the device type"
    assert expected_stderr in result.stderr, f"STDERR was: {result.stderr}"
    assert result.returncode == 2


def test_rendering_worker_option_is_passed_to_html_pipeline(monkeypatch):
    args = exporter_main.setup_argument_parser().parse_args(["--rendering-worker", "3"])
    create_html = MagicMock()
    monkeypatch.setattr(exporter_main.android_handler, "create_html", create_html)

    exporter_main.create_output_files(args, {})

    assert args.rendering_worker == 3
    assert create_html.call_args.kwargs["max_workers"] == 3


def test_licenses_is_only_available_in_nuitka_binary(command_runner):
    """The license notices are only embedded in the standalone binaries."""
    result = command_runner(["wtsexporter", "--licenses"], False)
    assert result.returncode == 2
    assert "--licenses is only available" in result.stderr, f"STDERR was: {result.stderr}"


def test_print_licenses_handles_characters_unavailable_in_console_encoding(
    tmp_path, monkeypatch
):
    """License notices should not fail when the console encoding is limited."""
    package_dir = tmp_path / "Whatsapp_Chat_Exporter"
    package_dir.mkdir()
    (tmp_path / exporter_main.LICENSES_FILENAME).write_text(
        "Copyright © 2024", encoding="utf-8"
    )
    monkeypatch.setattr(exporter_main, "__file__", str(package_dir / "__main__.py"))
    output = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding="cp950", errors="strict")
    monkeypatch.setattr(sys, "stdout", stdout)

    assert exporter_main.print_licenses() == 0
    stdout.flush()
    assert output.getvalue().decode("cp950") == r"Copyright \xa9 2024"


def test_banner_falls_back_when_stdout_cannot_encode_it(monkeypatch):
    """Output sent to a file or a pipe on Windows is often cp1252, which lacks the banner's characters."""
    output = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "argv", ["wtsexporter"])

    with pytest.raises(SystemExit) as error:
        exporter_main.main()

    assert error.value.code == 2  # the missing device type, reported after the banner
    stdout.flush()
    assert output.getvalue().decode("cp1252").strip() == (
        f"WhatsApp Chat Exporter {exporter_main.__version__}"
    )


def test_android(command_runner):
    ...


def test_ios(command_runner):
    ...

# Incremental merge

# Test data setup
BASE_PATH = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
chat_data_1 = {
    "12345678@s.whatsapp.net": {
        'aliases': [],
        "name": "Friend",
        "type": "ios",
        "my_avatar": os.path.join(BASE_PATH, "Media", "Profile", "Photo.jpg"),
        "their_avatar": os.path.join(BASE_PATH, "Media", "Profile", "12345678-1709851420.thumb"),
        "their_avatar_thumb": None,
        "status": None,
        "messages": {
            "24690": {
                "from_me": True,
                "timestamp": 1463926635.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B7E",
                "meta": False,
                "data": "I'm here",
                "safe": False,
                "sticker": False
            },
            "24691": {  # This message only exists in target
                "from_me": False,
                "timestamp": 1463926641.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B8E",
                "meta": False,
                "data": "Great to see you",
                "safe": False,
                "sticker": False
            }
        }
    }
}

chat_data_2 = {
    "12345678@s.whatsapp.net": {
        'aliases': [],
        "name": "Friend",
        "type": "ios",
        "my_avatar": os.path.join(BASE_PATH, "Media", "Profile", "Photo.jpg"),
        "their_avatar": os.path.join(BASE_PATH, "Media", "Profile", "12345678-1709851420.thumb"),
        "their_avatar_thumb": None,
        "status": None,
        "messages": {
            "24690": {
                "from_me": True,
                "timestamp": 1463926635.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B7E",
                "meta": False,
                "data": "I'm here",
                "safe": False,
                "sticker": False
            },
            "24692": {  # This message only exists in source
                "from_me": False,
                "timestamp": 1463926642.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B9E",
                "meta": False,
                "data": "Hi there!",
                "safe": False,
                "sticker": False
            },
        }
    }
}

# Expected merged data - should contain all messages with all fields initialized as they would be by Message class
chat_data_merged = {
    "12345678@s.whatsapp.net": {
        'aliases': [],
        "name": "Friend",
        "type": "ios",
        "my_avatar": os.path.join(BASE_PATH, "Media", "Profile", "Photo.jpg"),
        "their_avatar": os.path.join(BASE_PATH, "Media", "Profile", "12345678-1709851420.thumb"),
        "their_avatar_thumb": None,
        "status": None,
        "media_base": "",
        "messages": {
            "24690": {
                "from_me": True,
                "timestamp": 1463926635.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B7E",
                "meta": False,
                "data": "I'm here",
                "sender": None,
                "safe": False,
                "mime": None,
                "reply": None,
                "quoted_data": None,
                'reactions': {},
                "caption": None,
                "thumb": None,
                "original_mime": None,
                "file_name": None,
                "file_size": None,
                "file_type": None,
                "hd": False,
                "sd_data": None,
                "sticker": False,
                "message_type": None,
                "received_timestamp": None,
                "read_timestamp": None,
                "poll": None,
                "edited": False
            },
            "24691": {
                "from_me": False,
                "timestamp": 1463926641.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B8E",
                "meta": False,
                "data": "Great to see you",
                "sender": None,
                "safe": False,
                "mime": None,
                "reply": None,
                "quoted_data": None,
                'reactions': {},
                "caption": None,
                "thumb": None,
                "original_mime": None,
                "file_name": None,
                "file_size": None,
                "file_type": None,
                "hd": False,
                "sd_data": None,
                "sticker": False,
                "message_type": None,
                "received_timestamp": None,
                "read_timestamp": None,
                "poll": None,
                "edited": False
            },
            "24692": {
                "from_me": False,
                "timestamp": 1463926642.571629,
                "time": "10:17",
                "media": False,
                "key_id": "34B5EF10FBCA37B9E",
                "meta": False,
                "data": "Hi there!",
                "sender": None,
                "safe": False,
                "mime": None,
                "reply": None,
                "quoted_data": None,
                'reactions': {},
                "caption": None,
                "thumb": None,
                "original_mime": None,
                "file_name": None,
                "file_size": None,
                "file_type": None,
                "hd": False,
                "sd_data": None,
                "sticker": False,
                "message_type": None,
                "received_timestamp": None,
                "read_timestamp": None,
                "poll": None,
                "edited": False
            },
        }
    }
}


@pytest.fixture
def mock_filesystem():
    with (
        patch("os.path.exists") as mock_exists,
        patch("os.makedirs") as mock_makedirs,
        patch("os.path.getmtime") as mock_getmtime,
        patch("os.listdir") as mock_listdir,
        patch("os.walk") as mock_walk,
        patch("shutil.copy2") as mock_copy2,
    ):
        yield {
            "exists": mock_exists,
            "makedirs": mock_makedirs,
            "getmtime": mock_getmtime,
            "listdir": mock_listdir,
            "walk": mock_walk,
            "copy2": mock_copy2,
        }


def test_incremental_merge_new_file(mock_filesystem):
    """Test merging when target file doesn't exist"""
    source_dir = "/source"
    target_dir = "/target"
    media_dir = "media"

    # Setup mock filesystem
    mock_filesystem["exists"].side_effect = lambda x: x == "/source"
    mock_filesystem["listdir"].return_value = ["chat.json"]

    # Run the function
    incremental_merge(source_dir, target_dir, media_dir, 2, True)

    # Verify the operations
    mock_filesystem["makedirs"].assert_called_once_with(target_dir, exist_ok=True)
    mock_filesystem["copy2"].assert_called_once_with(
        os.path.join(source_dir, "chat.json"),
        os.path.join(target_dir, "chat.json")
    )


def test_incremental_merge_existing_file_with_changes(mock_filesystem):
    """Test merging when target file exists and has changes"""
    source_dir = "source"
    target_dir = "target"
    media_dir = "media"

    # Setup mock filesystem
    mock_filesystem["exists"].side_effect = lambda x: True
    mock_filesystem["listdir"].return_value = ["chat.json"]

    # Mock file operations with consistent path separators
    source_file = os.path.join(source_dir, "chat.json")
    target_file = os.path.join(target_dir, "chat.json")
    mock_file_content = {
        source_file: json.dumps(chat_data_2),
        target_file: json.dumps(chat_data_1),
    }

    written_chunks = []

    def mock_file_write(data):
        written_chunks.append(data)

    mock_write = MagicMock(side_effect=mock_file_write)

    with patch("builtins.open", mock_open()) as mock_file:
        def mock_file_read(filename, mode="r", encoding=None):
            if mode == 'w':
                file_mock = mock_open().return_value
                file_mock.write.side_effect = mock_write
                return file_mock
            else:
                # Use normalized path for lookup
                norm_filename = os.path.normpath(filename)
                content = mock_file_content.get(norm_filename, '')
                file_mock = mock_open(read_data=content).return_value
                return file_mock

        mock_file.side_effect = mock_file_read

        # Run the function
        incremental_merge(source_dir, target_dir, media_dir, 2, True)

        # Verify file operations using os.path.join
        mock_file.assert_any_call(source_file, encoding="utf-8")
        mock_file.assert_any_call(target_file, encoding="utf-8")
        mock_file.assert_any_call(target_file, "w", encoding="utf-8")

        # Rest of verification code...
        assert mock_write.called, "Write method was never called"
        written_data = json.loads(''.join(written_chunks))
        assert written_data is not None, "No data was written"
        assert written_data == chat_data_merged, "Merged data does not match expected result"

        messages = written_data["12345678@s.whatsapp.net"]["messages"]
        assert "24690" in messages, "Common message should be present"
        assert "24691" in messages, "Target-only message should be preserved"
        assert "24692" in messages, "Source-only message should be added"
        assert len(messages) == 3, "Should have exactly 3 messages"


def test_incremental_merge_existing_file_no_changes(mock_filesystem):
    """Test merging when target file exists but has no changes"""
    source_dir = "source"
    target_dir = "target"
    media_dir = "media"

    # Setup mock filesystem
    mock_filesystem["exists"].side_effect = lambda x: True
    mock_filesystem["listdir"].return_value = ["chat.json"]

    # Mock file operations with consistent path separators
    source_file = os.path.join(source_dir, "chat.json")
    target_file = os.path.join(target_dir, "chat.json")
    mock_file_content = {
        source_file: json.dumps(chat_data_1),
        target_file: json.dumps(chat_data_1),
    }

    with patch("builtins.open", mock_open()) as mock_file:
        def mock_file_read(filename, mode="r", encoding=None):
            if mode == 'w':
                file_mock = mock_open().return_value
                return file_mock
            else:
                # Use normalized path for lookup
                norm_filename = os.path.normpath(filename)
                content = mock_file_content.get(norm_filename, '')
                file_mock = mock_open(read_data=content).return_value
                return file_mock

        mock_file.side_effect = mock_file_read

        # Run the function
        incremental_merge(source_dir, target_dir, media_dir, 2, True)

        # Verify no write operations occurred on target file
        write_calls = [
            call for call in mock_file.mock_calls if call[0] == "().write"]
        assert len(write_calls) == 0


def test_incremental_merge_media_copy(mock_filesystem):
    """Test media file copying during merge"""
    source_dir = "source"
    target_dir = "target"
    media_dir = "media"

    # Setup mock filesystem
    mock_filesystem["exists"].side_effect = lambda x: True
    mock_filesystem["listdir"].return_value = ["chat.json"]
    mock_filesystem["walk"].return_value = [
        (os.path.join(source_dir, "media"), ["subfolder"], ["file1.jpg"]),
        (os.path.join(source_dir, "media", "subfolder"), [], ["file2.jpg"]),
    ]
    mock_filesystem["getmtime"].side_effect = lambda x: 1000 if "source" in x else 500

    # Mock file operations with consistent path separators
    source_file = os.path.join(source_dir, "chat.json")
    target_file = os.path.join(target_dir, "chat.json")
    mock_file_content = {
        source_file: json.dumps(chat_data_1),
        target_file: json.dumps(chat_data_1),
    }

    with patch("builtins.open", mock_open()) as mock_file:
        def mock_file_read(filename, mode="r", encoding=None):
            if mode == 'w':
                file_mock = mock_open().return_value
                return file_mock
            else:
                # Use normalized path for lookup
                norm_filename = os.path.normpath(filename)
                content = mock_file_content.get(norm_filename, '')
                file_mock = mock_open(read_data=content).return_value
                return file_mock

        mock_file.side_effect = mock_file_read

        # Run the function
        incremental_merge(source_dir, target_dir, media_dir, 2, True)

        # Verify media file operations
        assert mock_filesystem["makedirs"].call_count >= 2  # At least target dir and media dir
        assert mock_filesystem["copy2"].call_count == 2  # Two media files copied


def _merge_media_message(tmp_path, target_message, source_message):
    """Merge two exports of one chat with a single media message; return the merged message."""
    for folder, message in (("target", target_message), ("source", source_message)):
        (tmp_path / folder).mkdir()
        chat = {"type": "android", "name": "Friend", "messages": {"1": {
            "from_me": False, "timestamp": 1463926635, "time": "10:17", "key_id": "KEY1",
            "media": True, **message}}}
        (tmp_path / folder / "result.json").write_text(
            json.dumps({"12345678@s.whatsapp.net": chat}), encoding="utf-8")

    incremental_merge(str(tmp_path / "source"), str(tmp_path / "target"), "WhatsApp", None, False)

    merged = json.loads((tmp_path / "target" / "result.json").read_text(encoding="utf-8"))
    return merged["12345678@s.whatsapp.net"]["messages"]["1"]


EXPORTED_MEDIA = {"data": "Media/IMG-1.jpg", "mime": "image/jpeg", "meta": False,
                  "file_name": "IMG-1.jpg", "file_size": 665, "file_type": "JPG"}
MISSING_MEDIA = {"data": "The media is missing", "mime": "media", "meta": True}


def test_incremental_merge_keeps_media_deleted_from_device(tmp_path):
    """A file that is gone from the device must stay linked in the target"""
    merged = _merge_media_message(
        tmp_path, EXPORTED_MEDIA, {**MISSING_MEDIA, "reactions": {"You": "\U0001f44d"}})

    assert {key: merged[key] for key in EXPORTED_MEDIA} == EXPORTED_MEDIA
    # The rest of the message still comes from the newer export
    assert merged["reactions"] == {"You": "\U0001f44d"}


def test_incremental_merge_keeps_title_missing_in_older_export(tmp_path):
    """The title of a document is not lost if the target comes from a version that did not save it"""
    older = {"data": "Media/DOC-1.pdf", "mime": "application/pdf", "meta": False}

    merged = _merge_media_message(tmp_path, older, {**MISSING_MEDIA, "file_name": "Contract final"})

    assert merged["data"] == "Media/DOC-1.pdf"
    assert merged["file_name"] == "Contract final"


def test_incremental_merge_takes_media_found_later(tmp_path):
    """A file that only the newer export has replaces the missing media marker"""
    merged = _merge_media_message(tmp_path, MISSING_MEDIA, EXPORTED_MEDIA)

    assert {key: merged[key] for key in EXPORTED_MEDIA} == EXPORTED_MEDIA


def test_incremental_merge_takes_newer_media(tmp_path):
    """A file that both exports have is taken from the newer one"""
    newer = {**EXPORTED_MEDIA, "data": "Media/IMG-2.jpg", "file_name": "IMG-2.jpg"}

    merged = _merge_media_message(tmp_path, EXPORTED_MEDIA, newer)

    assert {key: merged[key] for key in newer} == newer


@pytest.mark.parametrize("target_message", [
    {**EXPORTED_MEDIA, "key_id": "KEY2"},  # Another message with the same row ID
    {"media": False, "data": None},  # Not a media message in the earlier export
    {**MISSING_MEDIA, "data": "The media has not been downloaded"},
])
def test_incremental_merge_keeps_marker_without_earlier_media(tmp_path, target_message):
    """The missing media marker stays if the target has no file for the message"""
    merged = _merge_media_message(tmp_path, target_message, MISSING_MEDIA)

    assert merged["data"] == "The media is missing"


# JSON UTF-8 output

"""JSON output is UTF-8 whatever the system's default encoding is.

On Windows the default is the ANSI code page (cp1256 for Arabic, cp1252 ...), so with
--avoid-encoding-json an emoji in any message stopped the export with UnicodeEncodeError.
The test runs the export in a child Python whose default encoding is ASCII (C locale, no UTF-8 mode).
"""

# light bulb + Arabic; the child gets it from its own (ASCII) source, not from argv
TEXT = "\U0001f4a1 \u0639\u0642\u062f"

CHILD = textwrap.dedent(r"""
    import locale, sys
    from types import SimpleNamespace
    assert locale.getpreferredencoding(False).lower() not in ("utf-8", "utf8"), "default encoding is UTF-8"
    from Whatsapp_Chat_Exporter.__main__ import export_json
    out = sys.argv[1]
    text = "\U0001f4a1 \u0639\u0642\u062f"
    # an ASCII chat name: here file names are ASCII too (on Windows they are always Unicode)
    data = {"111@s.whatsapp.net": {"name": "Office", "messages": {"1": {"data": text}}}}
    for per_chat in (True, False):
        args = SimpleNamespace(json="chats" if per_chat else "result.json", output=out, json_per_chat=per_chat,
                               telegram=False, avoid_encoding_json=True, pretty_print_json=None)
        export_json(args, data)
""")


def run_child(tmp_path):
    env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0",
               PYTHONIOENCODING="utf-8")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, "-X", "utf8=0", "-c", CHILD, str(tmp_path)],
                          env=env, capture_output=True, text=True, encoding="utf-8")


def test_json_is_written_as_utf8_without_utf8_mode(tmp_path):
    r = run_child(tmp_path)
    assert r.returncode == 0, r.stderr
    with open(tmp_path / "chats" / "Office.json", encoding="utf-8") as f:
        assert TEXT in f.read()
    with open(tmp_path / "result.json", encoding="utf-8") as f:
        assert json.load(f)["111@s.whatsapp.net"]["messages"]["1"]["data"] == TEXT

# Page links with base href

"""Previous/Next of a split chat keep the bare page name as href, under <base href="{{ media_base }}"> or without it."""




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
    # or page-load rewrite navigates from document.URL instead
    source = (TEMPLATES / template).read_text(encoding="utf-8")
    assert "document.baseURI !== document.URL" in source
    assert "new URL(originalHref, document.URL)" in source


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
