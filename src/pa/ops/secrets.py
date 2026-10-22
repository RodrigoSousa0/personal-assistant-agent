"""Secret store: a thin wrapper over exactly one keyring backend instance.

Tokens and passwords live in the Windows Credential Manager and nowhere else (AD-16, H-7). The
runtime factory builds `WinVaultKeyring` directly. It never calls `keyring.get_keyring()` or any
chainer, file or plaintext backend, because keyring's discovery could quietly pick one of those
and write a secret to disk. Secret values are never logged, printed, returned by `repr` or put
into exceptions; backend errors are replaced by a typed error that names the exception class only.
"""

from __future__ import annotations

import hmac
import secrets
import sys
from typing import Protocol, cast

from pa.core.results import ErrorCategory, PaError

SERVICE_NAME = "personal-assistant-agent"
CHECK_NAME = "pa-round-trip-check"


class SecretBackend(Protocol):
    """The three keyring backend methods the store uses."""

    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


class SecretStore:
    def __init__(self, backend: SecretBackend) -> None:
        self._backend = backend

    def __repr__(self) -> str:
        return f"SecretStore(service={SERVICE_NAME!r}, backend={type(self._backend).__name__})"

    def get(self, name: str) -> str | None:
        self._require_name(name)
        try:
            return self._backend.get_password(SERVICE_NAME, name)
        except Exception as exc:  # backend failures are untyped; never surface their text
            raise _backend_failure("read", exc) from None

    def set(self, name: str, value: str) -> None:
        self._require_name(name)
        try:
            self._backend.set_password(SERVICE_NAME, name, value)
        except Exception as exc:
            raise _backend_failure("write", exc) from None

    def delete(self, name: str) -> None:
        self._require_name(name)
        try:
            self._backend.delete_password(SERVICE_NAME, name)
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
    """The runtime secret store: WinVaultKeyring on Windows, otherwise a typed refusal."""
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
    return SecretStore(backend)
