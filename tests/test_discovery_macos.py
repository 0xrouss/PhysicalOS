"""Validate the macOS inventory when the last USB device is removed."""

from pathlib import Path


def test_no_ioreg_matches_yields_an_empty_usb_tree(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from discovery import macos

    monkeypatch.setattr(macos, "output", lambda argv: b"")
    assert macos.usb_tree() == []
