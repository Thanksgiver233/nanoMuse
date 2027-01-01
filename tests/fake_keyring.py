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

import json
import os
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


class FileKeyring(KeyringBackend):  # type: ignore[valid-type,misc]
    """The smallest keyring backend that behaves like a real one."""

    priority = 1  # type: ignore[assignment]

    def _path(self) -> Path:
        return Path(os.environ[STORE_ENV])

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
