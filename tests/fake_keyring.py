"""A file-backed keyring backend for tests.

The suite must never touch the developer's or CI runner's real credential
store. On a headless macOS runner, a real keychain lookup can wait forever
for an authorization prompt nobody can answer; on Windows, writing test keys
into Credential Manager would pollute the machine. ``tests/conftest.py``
points ``PYTHON_KEYRING_BACKEND`` at :class:`FileKeyring` and gives each test
its own store file, so child processes (the gatekeeper) read the same fake
keychain as the test process.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator
import tempfile
from pathlib import Path

try:
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError
except ImportError:  # an environment without the dev dependency installed

    class KeyringBackend:  # type: ignore[no-redef]
        priority = 1  # type: ignore[assignment]

    class PasswordDeleteError(Exception):  # type: ignore[no-redef]
        pass


STORE_ENV = "NANOMUSE_TEST_KEYRING_FILE"
# The gatekeeper tests install their own fake through
# install_fake_keychain, which names its file with this variable;
# it wins over the conftest store when both are set.
_FILE_ENV = "NANOMUSE_FAKE_KEYRING_FILE"
_BACKEND = "tests.fake_keyring.FileKeyring"


class FileKeyring(KeyringBackend):  # type: ignore[valid-type,misc]
    """The smallest keyring backend that behaves like a real one."""

    priority = 1  # type: ignore[assignment]

    def _path(self) -> Path:
        return Path(os.environ.get(_FILE_ENV) or os.environ[STORE_ENV])

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, str]) -> None:
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _slot(service: str, username: str) -> str:
        return f"{service}\0{username}"

    def get_password(self, service: str, username: str) -> str | None:
        return self._load().get(self._slot(service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        data = self._load()
        data[self._slot(service, username)] = password
        self._save(data)

    def delete_password(self, service: str, username: str) -> None:
        data = self._load()
        try:
            del data[self._slot(service, username)]
        except KeyError:
            raise PasswordDeleteError("no such password") from None
        self._save(data)


def install_fake_keychain(monkeypatch, tmp_path: Path) -> Path:  # type: ignore[no-untyped-def]
    """Point this process and its children at a fresh fake keychain file.

    ``PYTHONPATH`` gains the repository root so the child can import the
    backend wherever pytest was started from. Prefer ``fake_keychain``,
    which also restores the backend this process had before."""
    store_file = tmp_path / "fake-keyring.json"
    monkeypatch.setenv(_FILE_ENV, str(store_file))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", _BACKEND)
    # The parent process too, explicitly: keyring caches the backend it
    # first loaded, so the environment alone would not move a parent that
    # already touched the real keychain in an earlier test.
    try:
        import keyring

        keyring.set_keyring(FileKeyring())
    except ImportError:
        pass
    root = str(Path(__file__).resolve().parent.parent)
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", root + (os.pathsep + existing if existing else ""))
    return store_file


@contextlib.contextmanager
def fake_keychain(monkeypatch, tmp_path: Path) -> Iterator[Path]:  # type: ignore[no-untyped-def]
    """Install the fake keychain for one test, then put the old backend back.

    ``keyring.set_keyring`` has no unset, and monkeypatch only restores the
    environment: without this, the fake stayed installed for every later
    test in the process, pointing at a tmp file that no longer exists, so
    a later ``get_password`` silently answered empty and a later
    ``set_password`` failed instead of reaching the real backend. Restoring
    the previous backend object (or None, meaning not loaded yet, so the
    next use detects afresh) keeps the fake inside the test that asked
    for it."""
    try:
        import keyring
        import keyring.core
    except ImportError:
        keyring = None  # type: ignore[assignment]
    previous = keyring.core._keyring_backend if keyring is not None else None
    store_file = install_fake_keychain(monkeypatch, tmp_path)
    try:
        yield store_file
    finally:
        if keyring is not None:
            keyring.core._keyring_backend = previous
