from __future__ import annotations

import os
import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nanomuse.config import Settings

# The address every ``.example`` host resolves to in the tests. It has to count as public for
# the SSRF guard, and Python's ``ipaddress`` files the documentation ranges (TEST-NET-1 to 3,
# ``2001:db8::/32``) under ``is_private``, so this is the address ``example.com`` answered for
# years. Nothing is ever sent to it: every fetch in the tests goes through a mocked transport.
EXAMPLE_HOST_ADDRESS = "93.184.216.34"


def _is_example_host(host: bytes | str | None) -> bool:
    return isinstance(host, str) and (host == "example" or host.endswith(".example"))


@pytest.fixture(autouse=True)
def _example_hosts_resolve_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """``.example`` hosts answer a fixed public address without asking the resolver.

    The web tools run ``_is_private_host`` (``socket.getaddrinfo``) on a host before the
    mocked transport sees the request. The reserved ``.example`` TLD is NXDOMAIN on most
    resolvers, which the guard treats as "not private", but a resolver that sinkholes
    unknown names to ``127.0.0.1`` or ``0.0.0.0`` made the guard refuse ``shop.example``
    and three tests failed on that machine only (#339). Every other host, numeric
    literals included, still goes to the real function.
    """
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(
        host: bytes | str | None, port: bytes | str | int | None, *args: Any, **kwargs: Any
    ) -> Any:
        if _is_example_host(host):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (EXAMPLE_HOST_ADDRESS, port or 0))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


#: proxy variables, in both cases: a shell behind a corporate proxy (or a runtime
#: whose NO_PROXY carries bracketed IPv6 literals) made httpx fail in test setup
#: with ``Invalid port: ':1]'`` before any test code ran. Clearing them here is what
#: keeps the suite green on such machines; a test that needs a proxy uses the
#: ``dead_proxy`` fixture (or sets the variables itself) instead of the ambient ones.
_PROXY_VARIABLES: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


@pytest.fixture(autouse=True)
def _own_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The developer's shell does not reach the tests.

    ``load_settings`` honours ``NANOMUSE_*`` and the provider key variables over the
    config file, so a ``NANOMUSE_DATA_DIR`` exported for a trial run sent a test's skills
    into that data directory, and an exported ``OPENAI_API_KEY`` shows a "no key" test a
    key. The proxy variables go too: httpx reads them when a client is built, and a
    ``NO_PROXY`` with bracketed IPv6 literals breaks that build on the whole suite.
    Each test starts without them; one that needs a variable sets it itself.
    """
    for name in list(os.environ):
        if (
            name.startswith("NANOMUSE_")
            or name in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY")
            or name in _PROXY_VARIABLES
        ):
            monkeypatch.delenv(name, raising=False)

    # The real OS keychain is part of the machine, not the test. A headless
    # macOS runner can block forever in a keychain lookup waiting for an
    # authorization prompt nobody can answer, and a Windows run would write
    # test keys into Credential Manager. Point keyring at the file-backed
    # fake in tests/fake_keyring.py with a store inside this test's tmp_path;
    # child processes inherit both variables and read the same fake. The
    # repository root goes on PYTHONPATH so a child started from another
    # directory can still import the backend.
    root = str(Path(__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "tests.fake_keyring.FileKeyring")
    monkeypatch.setenv("NANOMUSE_TEST_KEYRING_FILE", str(tmp_path / "test-keyring.json"))
    pythonpath = os.environ.get("PYTHONPATH", "")
    if root not in pythonpath.split(os.pathsep):
        monkeypatch.setenv("PYTHONPATH", root + (os.pathsep + pythonpath if pythonpath else ""))
    # keyring caches the backend it first loaded, so the environment alone
    # would not move a parent process that already touched a real backend.
    try:
        import keyring

        from tests.fake_keyring import FileKeyring

        keyring.set_keyring(FileKeyring())
    except ImportError:
        pass


@pytest.fixture()
def dead_proxy(monkeypatch: pytest.MonkeyPatch) -> str:
    """A proxy nothing answers on, in the variables a proxy client reads.

    The requests these tests make are to ``127.0.0.1``, and a client that consults the
    environment's proxy sends them there instead: with this one every such call fails, so a
    test that passes proves the call went straight to the loopback. ``NO_PROXY`` is cleared
    first, since a developer's shell may carry one that would hide the bug again.
    """
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    return "http://127.0.0.1:9"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.agent.workspace = tmp_path / "workspace"
    s.llm.api_key = "test"
    s.llm.stream = False
    s.ensure_dirs()
    return s


@pytest.fixture(autouse=True)
def _close_sqlite_connections(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Close every SQLite connection a test opened and left behind.

    The runtime closes its stores on ``close()``; a test that builds a store, an app or a
    service and never stops it would otherwise leave the connection to the garbage
    collector, which reports it as an unclosed-database ResourceWarning in some later,
    unrelated test. Closing an already closed connection is a no-op, so the runtime's own
    closes are unaffected.
    """
    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect)
    yield
    for conn in opened:
        try:
            conn.close()
        except sqlite3.ProgrammingError:  # pragma: no cover - closed from another thread
            pass
