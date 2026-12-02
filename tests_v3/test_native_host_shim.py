"""The development Native Messaging shim is written with real CRLF endings, once."""

from __future__ import annotations

from download_sorter import chrome_bridge


def test_shim_has_plain_crlf_and_is_not_rewritten(tmp_path, monkeypatch):
    monkeypatch.delattr(chrome_bridge.sys, "frozen", raising=False)
    shim = chrome_bridge.resolve_native_host_target(tmp_path)
    data = shim.read_bytes()
    assert b"\r\n" in data
    assert b"\r\r\n" not in data
    first_mtime = shim.stat().st_mtime_ns

    writes: list[bytes] = []
    real_write = type(shim).write_bytes
    monkeypatch.setattr(type(shim), "write_bytes", lambda self, b: writes.append(b) or real_write(self, b))
    again = chrome_bridge.resolve_native_host_target(tmp_path)
    assert again == shim
    assert writes == []
    assert shim.stat().st_mtime_ns == first_mtime
