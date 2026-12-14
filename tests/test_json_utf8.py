"""JSON output is UTF-8 whatever the system's default encoding is.

On Windows the default is the ANSI code page (cp1256 for Arabic, cp1252 ...), so with
--avoid-encoding-json an emoji in any message stopped the export with UnicodeEncodeError.
The test runs the export in a child Python whose default encoding is ASCII (C locale, no UTF-8 mode).
"""
import json
import os
import subprocess
import sys
import textwrap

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
