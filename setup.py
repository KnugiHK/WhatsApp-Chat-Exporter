"""Setuptools build script.

All package metadata lives in pyproject.toml. This file only exists to
guard the vendored lzfse package: pyproject.toml installs it as a
top-level package from the vendor/lzfse-py submodule, but setuptools
silently omits the package when the directory is missing, which would
produce builds without iOS end-to-end encrypted backup support. Fail
with instructions instead.
"""
import os

from setuptools import setup

LZFSE_PACKAGE = os.path.join("vendor", "lzfse-py", "lzfse")
if not os.path.isfile(os.path.join(LZFSE_PACKAGE, "__init__.py")):
    raise SystemExit(
        "The vendored lzfse package (vendor/lzfse-py) is not checked out. "
        "Run 'git submodule update --init' and rebuild."
    )

setup()
