"""Secret store: a thin wrapper over exactly one keyring backend instance.

Tokens and passwords live in the Windows Credential Manager and nowhere else (AD-16, H-7). The
runtime factory builds `WinVaultKeyring` directly. It never calls `keyring.get_keyring()` or any
chainer, file or plaintext backend, because keyring's discovery could quietly pick one of those
and write a secret to disk. Secret values are never logged, printed, returned by `repr` or put
into exceptions; backend errors are replaced by a typed error that names the exception class only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
from pathlib import Path
from typing import Protocol, cast

from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings

SERVICE_NAME = "personal-assistant-agent"
CHECK_NAME = "pa-round-trip-check"


class SecretBackend(Protocol):
    """The three keyring backend methods the store uses."""

    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


def service_name_for(data_dir: Path, mode: RuntimeMode = RuntimeMode.PERSONAL) -> str:
    """The keyring namespace of one instance, derived from its data directory and mode.

    Personal mode always keeps the original name, whatever the data directory: an owner may point
    PA_DATA_DIR at an encrypted volume, and their stored secrets must not move. Any other mode
    (fixture or demo) gets the name plus a short hash of its mode and resolved path, so it neither
    reads nor overwrites the personal secrets and two instances can coexist. The path is
    case-folded because Windows paths are case-insensitive.
    """
    if mode is RuntimeMode.PERSONAL:
        return SERVICE_NAME
    key = f"{mode}|{str(data_dir.resolve()).casefold()}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{SERVICE_NAME}-{digest}"


class SecretStore:
    def __init__(self, backend: SecretBackend, service: str = SERVICE_NAME) -> None:
        self._backend = backend
        self._service = service

    def __repr__(self) -> str:
        return f"SecretStore(service={self._service!r}, backend={type(self._backend).__name__})"

    def get(self, name: str) -> str | None:
        self._require_name(name)
        try:
            return self._backend.get_password(self._service, name)
        except Exception as exc:  # backend failures are untyped; never surface their text
            raise _backend_failure("read", exc) from None

    def set(self, name: str, value: str) -> None:
        self._require_name(name)
        try:
            self._backend.set_password(self._service, name, value)
        except Exception as exc:
            raise _backend_failure("write", exc) from None

    def delete(self, name: str) -> None:
        self._require_name(name)
        try:
            self._backend.delete_password(self._service, name)
        except Exception as exc:
            raise _backend_failure("delete", exc) from None

    def round_trip_check(self) -> None:
        """Write, read and delete a random throwaway value under `CHECK_NAME`.

        Raises `PaError(SOURCE_UNAVAILABLE)` if any step fails or the value does not come back
        exactly; it also confirms the delete took effect so no probe value lingers.
        """
        value = secrets.token_urlsafe(24)
        self.set(CHECK_NAME, value)
        try:
            stored = self.get(CHECK_NAME)
            if stored is None or not hmac.compare_digest(stored, value):
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    "secret store did not return the value written",
                )
        finally:
            # Always try to remove the probe value; a failed delete only matters if the
            # round trip itself succeeded (otherwise the earlier error is the more useful one).
            try:
                self.delete(CHECK_NAME)
            except PaError:
                delete_failed = True
            else:
                delete_failed = False
        if delete_failed:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "secret store delete failed")
        if self.get(CHECK_NAME) is not None:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "secret store delete left the value readable"
            )

    @staticmethod
    def _require_name(name: str) -> None:
        if not name:
            raise PaError(ErrorCategory.INVALID_INPUT, "secret name is empty")


def _backend_failure(operation: str, exc: Exception) -> PaError:
    return PaError(
        ErrorCategory.SOURCE_UNAVAILABLE,
        f"secret store {operation} failed ({type(exc).__name__})",
    )


def _platform() -> str:
    return sys.platform


def secret_store_platform() -> bool:
    """Whether this platform has the approved secret store at all (Windows), without opening
    it: a screen that reads no secret can still say that setup will need one."""
    return _platform() == "win32"


def _new_winvault_backend() -> SecretBackend:
    """Build the Windows Credential Manager backend; import is lazy so other platforms load."""
    try:
        from keyring.backends.Windows import WinVaultKeyring
    except Exception as exc:  # pywin32 missing or the module unusable
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            f"Windows Credential Manager backend cannot be loaded ({type(exc).__name__})",
        ) from None
    # keyring's backend methods are loosely typed (credential objects, decorated setters); the
    # three calls the store makes do match SecretBackend at runtime.
    return cast("SecretBackend", WinVaultKeyring())


def open_windows_secret_store() -> SecretStore:
    """The runtime secret store: WinVaultKeyring on Windows, otherwise a typed refusal.

    The namespace follows the instance's data directory and mode (`PA_DATA_DIR`, `PA_MODE`, as
    `Settings` reads them), so every caller, with or without a `Settings` in hand, lands in the
    same one."""
    if _platform() != "win32":
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "secrets need the Windows Credential Manager; this platform has no approved backend",
        )
    backend = _new_winvault_backend()
    if not getattr(backend, "viable", False):
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "Windows Credential Manager backend is not viable (is pywin32 installed?)",
        )
    settings = Settings()
    return SecretStore(backend, service_name_for(settings.data_dir, settings.mode))
