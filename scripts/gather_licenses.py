#!/usr/bin/env python3
"""Collect third-party license notices for the standalone binaries.

The standalone binaries are built with Nuitka. This script reads the installed
package metadata and writes every license text into a single file that is
embedded into the binary with ``--include-data-files``. Run it after installing
the project dependencies (see .github/workflows/compile-binary.yml).
"""

from __future__ import annotations

import importlib.metadata
import sys
from pathlib import Path

DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "THIRD-PARTY-NOTICES.txt"

# Distributions that may be bundled in the Nuitka standalone binaries. Optional
# dependencies are included when they happen to be installed.
BUNDLED_DISTRIBUTIONS = (
    "Jinja2",
    "MarkupSafe",
    "tqdm",
    "pycryptodome",
    "javaobj-py3",
    "ordered-set",
    "zstandard",
    "piexif",
    "Pillow",
    "Nuitka",
)

LICENSE_FILE_PREFIXES = (
    "license",
    "licence",
    "copying",
    "notice",
    "authors",
    "copyright",
)

HEADER = """THIRD-PARTY SOFTWARE NOTICES
============================

WhatsApp Chat Exporter is distributed with the following third-party
software. Each section lists the component, its version, its license,
and the license text distributed with the corresponding package.
"""

# Vendored source code that is not installed from PyPI and must always be
# included in the notices.
BUNDLED_SOURCE_NOTICES = (
    """================================================================================
bplist-python
License: MIT
Project: https://github.com/farcaller/bplist-python
================================================================================
Copyright (C) 2009-2011 Vladimir "Farcaller" Pouzanov farcaller@gmail.com

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.""",
)


def _license_expression(metadata) -> str:
    """Return a short license expression for a distribution."""
    expression = (metadata.get("License-Expression") or "").strip()
    if expression:
        return expression

    license_field = (metadata.get("License") or "").strip()
    if license_field and len(license_field) <= 100:
        return license_field

    classifiers = metadata.get_all("Classifier") or []
    for classifier in classifiers:
        prefix = "License :: OSI Approved :: "
        if classifier.startswith(prefix):
            return classifier[len(prefix):]

    for classifier in classifiers:
        if classifier.startswith("License ::"):
            return classifier.rsplit("::", 1)[-1].strip()

    return "See license text below" if license_field else "Unknown"


def _project_url(metadata) -> str | None:
    """Return the project's homepage or source URL, if known."""
    homepage = (metadata.get("Home-page") or "").strip()
    if homepage:
        return homepage

    for value in metadata.get_all("Project-URL") or []:
        label, _, url = value.partition(",")
        if url and label.strip().lower() in {"homepage", "source", "repository"}:
            return url.strip()

    return None


def _is_distribution_license_file(entry) -> bool:
    """Return True for a distribution's own license files.

    Only files at the distribution root or under the ``*.dist-info/licenses``
    directory are considered. Package source trees often contain nested
    vendored licenses and templates whose names also start with "license";
    pulling those in duplicates notices and can end the output with unrelated
    source files.
    """
    if not entry.name.lower().startswith(LICENSE_FILE_PREFIXES):
        return False

    parts = entry.parts
    if len(parts) == 1:
        return True

    return (
        parts[0].lower().endswith(".dist-info")
        and (len(parts) == 2 or parts[1].lower() == "licenses")
    )


def _license_texts(distribution) -> list[tuple[str, str]]:
    """Read the license files shipped with a distribution."""
    sections: list[tuple[str, str]] = []
    seen: set[str] = set()

    for entry in distribution.files or []:
        if not _is_distribution_license_file(entry):
            continue

        try:
            text = Path(distribution.locate_file(entry)).read_text(
                encoding="utf-8", errors="replace"
            ).strip()
        except OSError:
            continue

        if not text or text in seen:
            continue

        seen.add(text)
        sections.append((str(entry), text))

    return sections


def _fallback_license_text(metadata) -> str | None:
    """Some distributions put the full license text in the License field."""
    license_field = (metadata.get("License") or "").strip()
    if len(license_field) > 100:
        return license_field
    return None


def gather_licenses(output: Path = DEFAULT_OUTPUT) -> Path:
    """Write the third-party notices for all bundled distributions."""
    blocks: list[str] = list(BUNDLED_SOURCE_NOTICES)

    for distribution_name in BUNDLED_DISTRIBUTIONS:
        try:
            distribution = importlib.metadata.distribution(distribution_name)
        except importlib.metadata.PackageNotFoundError:
            print(
                f"gather_licenses: {distribution_name} is not installed, skipping.",
                file=sys.stderr,
            )
            continue

        metadata = distribution.metadata
        name = metadata.get("Name") or distribution_name
        license_files = _license_texts(distribution)
        fallback_text = _fallback_license_text(metadata)

        separator = "=" * 80
        block = [
            separator,
            f"{name} {distribution.version}",
            f"License: {_license_expression(metadata)}",
        ]

        url = _project_url(metadata)
        if url:
            block.append(f"Project: {url}")

        block.append(separator)

        if license_files:
            for filename, text in license_files:
                block.extend((f"--- {filename} ---", text))
        elif fallback_text:
            block.append(fallback_text)
        else:
            block.append(
                "No license text was found in the installed package metadata. "
                "See the project URL above for the applicable license."
            )

        blocks.append("\n".join(block))

    content = HEADER + "\n" + "\n\n".join(blocks) + "\n"
    output.write_text(content, encoding="utf-8", newline="\n")
    return output


def main(argv: list[str] | None = None) -> int:
    """Run the license gatherer."""
    args = sys.argv[1:] if argv is None else argv
    output = Path(args[0]) if args else DEFAULT_OUTPUT
    path = gather_licenses(output)
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
