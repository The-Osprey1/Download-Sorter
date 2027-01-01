"""Single-instance local socket IPC (PySide6 QLocalServer / QLocalSocket)."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import time
import sys
from typing import Any

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def _windows_user() -> str:
    """The signed-in Windows account, asked of Windows: a helper may run without the usual environment variables."""
    import ctypes
    from ctypes import wintypes

    try:
        size = wintypes.DWORD(257)
        buf = ctypes.create_unicode_buffer(size.value)
        if ctypes.WinDLL("advapi32").GetUserNameW(buf, ctypes.byref(size)):
            return buf.value
    except (OSError, AttributeError):
        pass
    return ""


def _desktop_scoped_ipc_name(base: str = "DownloadSorterV3_IPC", *, per_user: bool = True) -> str:
    """Scope IPC by Windows account, and by desktop name so other desktops never hijack the user's desktop.

    Two people signed in on one PC share the pipe names: with one name for both, the
    second person's app could not listen, and their commands went to the first one's app.
    """
    if sys.platform != "win32":
        return base
    user = _windows_user() if per_user else ""
    if user:
        # A short code, not the name itself: every account on the PC can list the pipes.
        base = f"{base}_{hashlib.sha256(user.lower().encode('utf-8')).hexdigest()[:12]}"
    try:
        import ctypes

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        hdesk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        if hdesk:
            buf = ctypes.create_unicode_buffer(256)
            if u32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), None):
                desk = "".join(ch for ch in buf.value if ch.isalnum() or ch in ("_", "-"))
                if desk and desk.lower() != "default":
                    return f"{base}_{desk}"
    except Exception:
        pass
    return base


DEFAULT_IPC_NAME = _desktop_scoped_ipc_name()
# The name versions before 5.0 listen on. The lock file keeps it: it sits in each person's own
# settings folder, and an older copy that is still running must be noticed.
SHARED_IPC_NAME = _desktop_scoped_ipc_name(per_user=False)


class DeferredReply:
    """A reply that will be ready later.

    A handler returns one of these for work that must not run on the GUI thread
    (sorting, undo). The connection stays open; ``resolve()`` - called on the GUI
    thread when the work is done - writes the JSON reply and closes it.
    """

    def __init__(self) -> None:
        self._send: Callable[[dict[str, Any]], None] | None = None
        self._response: dict[str, Any] | None = None

    @property
    def resolved(self) -> bool:
        return self._response is not None

    def resolve(self, response: dict[str, Any]) -> None:
        if self._response is not None:
            return  # only the first answer is sent
        self._response = dict(response)
        if self._send is not None:
            self._send(self._response)

    def _bind(self, send: Callable[[dict[str, Any]], None]) -> None:
        self._send = send
        if self._response is not None:  # resolved before the server got it back
            send(self._response)


class IPCServer(QObject):
    """Receive JSON commands from secondary CLI invocations in the single running process.

    ``handler(request)`` returns either the reply dict (answered at once) or a
    ``DeferredReply`` (answered when the handler resolves it).
    """

    def __init__(
        self,
        handler: Callable[[dict[str, Any]], "dict[str, Any] | DeferredReply"],
        server_name: str = DEFAULT_IPC_NAME,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._handler = handler
        self.server_name = server_name
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_connection)
        # Connections that are open right now, so stop() can close them before
        # the server goes away.
        self._sockets: set[QLocalSocket] = set()

    def start(self) -> bool:
        QLocalServer.removeServer(self.server_name)
        return self._server.listen(self.server_name)

    def stop(self) -> None:
        """Stop listening and drop every open connection.

        A connection left open here would still have events queued for it (data
        to read, its own delayed delete) when the server is destroyed, and Qt
        then touches freed memory the next time events are processed.
        """
        self._server.close()
        for sock in list(self._sockets):
            self._forget(sock)
            try:
                sock.readyRead.disconnect(self._on_ready_read)
                sock.disconnected.disconnect(self._on_disconnected)
            except (RuntimeError, TypeError):
                pass
            try:
                sock.abort()
                sock.deleteLater()
            except RuntimeError:
                pass  # already deleted on the Qt side

    def _forget(self, sock: QLocalSocket) -> None:
        self._sockets.discard(sock)

    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            # Bound methods, not lambdas: a lambda holding the socket keeps it (and
            # this server) alive in Python after Qt has already deleted them.
            self._sockets.add(sock)
            sock.readyRead.connect(self._on_ready_read)
            sock.disconnected.connect(self._on_disconnected)
            if sock.bytesAvailable() > 0:
                self._handle_socket(sock)

    def _on_ready_read(self) -> None:
        sock = self.sender()
        if isinstance(sock, QLocalSocket):
            self._handle_socket(sock)

    def _on_disconnected(self) -> None:
        sock = self.sender()
        if isinstance(sock, QLocalSocket):
            self._forget(sock)
            sock.deleteLater()

    def _handle_socket(self, sock: QLocalSocket) -> None:
        # A long request arrives in pieces: wait until its whole line is here.
        if not sock.canReadLine():
            return
        raw = bytes(sock.readLine()).decode("utf-8", errors="ignore").strip()
        if not raw:
            return
        try:
            req = json.loads(raw)
            if not isinstance(req, dict):
                req = {"cmd": ""}
            resp = self._handler(req)
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        if isinstance(resp, DeferredReply):
            resp._bind(lambda late, s=sock: self._send_reply(s, late))
            return
        self._send_reply(sock, resp)

    @staticmethod
    def _send_reply(sock: QLocalSocket, resp: dict[str, Any]) -> None:
        """Write the reply and hang up. Must run on the GUI thread (socket's thread)."""
        try:
            import shiboken6

            if not shiboken6.isValid(sock):
                return  # the caller gave up and the socket is already gone
            if sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
                return
            sock.write((json.dumps(resp) + "\n").encode("utf-8"))
            sock.flush()
            sock.disconnectFromServer()
        except RuntimeError:
            pass


def send_ipc_command(
    cmd: str,
    payload: dict[str, Any] | None = None,
    *,
    server_name: str = DEFAULT_IPC_NAME,
    timeout_ms: int = 1200,
    reply_timeout_ms: int | None = None,
    if_silent: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Send a JSON command to a running Download Sorter v3 instance, or None if not running.

    ``if_silent`` is returned instead of None when the app is running and got the command
    but gave no answer in time. It may still be doing the work, so a caller that would do
    the same thing itself after None must pass this and leave it to the app.

    ``timeout_ms`` covers connecting and sending; ``reply_timeout_ms`` (default: the
    same) is how long to wait for the answer. Commands that move files are answered
    only when the work is finished, so their callers pass a longer reply timeout.
    """
    sock = QLocalSocket()
    sock.connectToServer(server_name)
    if not sock.waitForConnected(timeout_ms):
        return None
    req = {"cmd": cmd, **(payload or {})}
    sock.write((json.dumps(req) + "\n").encode("utf-8"))
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    # A long answer (a big folder list) arrives in pieces: read until its line ends,
    # the app hangs up, or time runs out.
    wait_ms = timeout_ms if reply_timeout_ms is None else reply_timeout_ms
    deadline = time.monotonic() + wait_ms / 1000.0
    data = bytearray()
    while b"\n" not in data:
        left = int((deadline - time.monotonic()) * 1000)
        if left <= 0:
            break
        if sock.bytesAvailable() <= 0 and not sock.waitForReadyRead(left):
            data += bytes(sock.readAll())
            break  # hung up, or nothing more in time
        data += bytes(sock.readAll())
    sock.abort()
    raw = bytes(data).decode("utf-8", errors="ignore").strip()
    if not raw:
        return if_silent
    try:
        data = json.loads(raw.splitlines()[0])
        return data if isinstance(data, dict) else if_silent
    except ValueError:
        return if_silent
