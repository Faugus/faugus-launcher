"""Regression tests for faugus.utils.parse_lnk_target_path.

utils.py imports Gtk/Adw at module level, so stub those (and the faugus
submodules it pulls names from) before importing it; the function under
test is pure byte parsing.
"""
import os
import struct
import sys
import tempfile
import types
import unittest


class _Dummy:
    def __call__(self, *a, **k):
        return _Dummy()

    def __getattr__(self, attr):
        return _Dummy()

    def __add__(self, other):
        return 0

    __radd__ = __add__


class _DummyMeta(type):
    def __getattr__(cls, attr):
        return _Dummy()


def _stub_module(name):
    module = types.ModuleType(name)

    def __getattr__(attr):
        if attr.isupper():
            return ""
        if attr[0].isupper():
            return _DummyMeta(attr, (), {})
        return lambda *a, **k: None

    module.__getattr__ = __getattr__
    sys.modules[name] = module
    return module


try:
    import gi  # noqa: F401
except ImportError:
    gi = _stub_module("gi")
    gi.require_version = lambda *a: None
    repository = _stub_module("gi.repository")
    for sub in ("Gtk", "Gdk", "Gio", "GLib", "GdkPixbuf", "Pango",
                "GObject", "Adw"):
        setattr(repository, sub, _stub_module(f"gi.repository.{sub}"))
    repository.Gtk.STYLE_PROVIDER_PRIORITY_USER = 0
    for sub in ("faugus.path_manager", "faugus.steam_setup", "faugus.core"):
        _stub_module(sub)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from faugus.utils import parse_lnk_target_path  # noqa: E402


def make_lnk(path):
    header = bytearray(76)
    header[:4] = b"\x4c\x00\x00\x00"
    struct.pack_into("<I", header, 20, 0x02)  # HasLinkInfo
    encoded = path.encode("utf-16-le") + b"\x00\x00"
    header_size = 0x24
    link_info = struct.pack(
        "<IIIIIII", header_size + len(encoded), header_size, 1, 0, 0, 0, 0
    ) + struct.pack("<I", header_size) + b"\x00" * 4
    fd, name = tempfile.mkstemp(suffix=".lnk")
    with os.fdopen(fd, "wb") as f:
        f.write(bytes(header) + link_info + encoded)
    return name


class TestParseLnkTargetPath(unittest.TestCase):
    def parse(self, path):
        name = make_lnk(path)
        self.addCleanup(os.unlink, name)
        return parse_lnk_target_path(name)

    def test_ascii_path(self):
        self.assertEqual(self.parse(r"C:\Games\game.exe"), r"C:\Games\game.exe")

    def test_path_with_zero_low_byte_character(self):
        # U+4E00 (一) has a zero low byte; the terminator search must not
        # match across UTF-16 code units and truncate the path.
        self.assertEqual(self.parse("C:\\Games\\一键启动.exe"),
                         "C:\\Games\\一键启动.exe")
        self.assertEqual(self.parse("C:\\Ābc.exe"), "C:\\Ābc.exe")


if __name__ == "__main__":
    unittest.main()
