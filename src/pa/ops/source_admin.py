"""Disconnecting a source, and removing the Google sign-in (D11.7b).

Disconnect is `set_connection_state(REVOKED)`: the repository bumps the generation and cancels the
connection's pending and leased jobs in the same transaction, so nothing created before the
disconnect can read or publish afterwards, and the evidence check of `memory/evidence.py` keeps
what was read out of the chat agent's context pack and `search` tool. Nothing is erased (D10):
what John AI already read stays on this computer, unused. `john onboard google` reconnects the same
connection (`register_connection` re-consents a revoked one).

**Confirmation.** A chat never disconnects by itself. A request becomes a pending entry in a
`ConfirmationBook`, bound to (owner, channel, chat) by the transport. The owner confirms it with an
inline button whose token is the book's one-use code (R4), or by typing the code (the fallback);
both redeem the same entry, so a code works once, for 10 minutes, in the chat it was issued for,
and five wrong ones lock redemption. A forwarded or quoted `/sources disconnect` never reaches this
module: the router refuses those before it.

**Google sign-in.** It is removed only when both Google sources are disconnected and the owner said
yes. The refresh token and the granted scopes are deleted from the keyring; the client file and the
recorded account stay, so signing in again is one step.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pa.connectors.google_auth import GRANTED_SCOPES_KEY, REFRESH_TOKEN_KEY
from pa.connectors.whatsapp import OWN_IDENTITY_FILE_NAME, WHATSAPP_PROVIDER, ChatNames
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ConnectionState, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import interface_of
from pa.ops.secrets import SecretStore
from pa.ops.tools_catalog import ACCOUNTS
from pa.web.confirm import Binding, ConfirmationBook, Decided, HeldItem, Issued

GOOGLE_PROVIDERS = ("gmail", "google_calendar")
# Shipped skills that stop working without a source. No shipped skill reads a connection today
# (flight search uses the web), so the table is empty; a skill that needs one is added here once.
SKILLS_NEEDING: dict[str, tuple[str, ...]] = {}


@dataclass(frozen=True, slots=True)
class DisconnectRequest:
    key: str  # gmail, calendar or whatsapp
    connection_id: str
    label: str


@dataclass(frozen=True, slots=True)
class Disconnected:
    key: str
    label: str
    google_signin_removable: bool  # both Google sources are now disconnected


def used_by(key: str) -> tuple[str, ...]:
    return SKILLS_NEEDING.get(key, ())


class SourceActions:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        secrets: SecretStore | None = None,
        book: ConfirmationBook[DisconnectRequest] | None = None,
        whatsapp_folder: Path | None = None,
    ) -> None:
        self._whatsapp_folder = whatsapp_folder
        self._store = store
        self._clock = clock
        self._secrets = secrets
        self._book: ConfirmationBook[DisconnectRequest] = (
            book if book is not None else ConfirmationBook(clock)
        )

    # --- finding the connection ---------------------------------------------------------------

    def find(self, ctx: TrustedContext, key: str) -> DisconnectRequest:
        spec = next((a for a in ACCOUNTS if a[0] == key), None)
        if spec is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "not a source that can be disconnected")
        found = self._store.connections.list_connections(ctx, provider=spec[1])
        if not found:
            raise PaError(ErrorCategory.INVALID_INPUT, "that source is not connected")
        return DisconnectRequest(key, found[-1].connection_id, spec[2])

    # --- the pending request ------------------------------------------------------------------

    def request(self, ctx: TrustedContext, key: str, binding: Binding) -> tuple[Issued, str]:
        """Hold a disconnect under a one-use code for this chat. Returns the code and the label.
        A newer request for the same source replaces the older one, so an old button stops
        working."""
        wanted = self.find(ctx, key)
        issued = self._book.issue(
            binding,
            wanted,
            digest=f"disconnect:{key}",
            subject=f"disconnect:{key}",
            asked_in=interface_of(binding.chat_ref),
        )
        return issued, wanted.label

    def redeem(
        self, binding: Binding, code: str, *, count_wrong: bool = True, answer: str = "yes"
    ) -> DisconnectRequest:
        """Consume a code from this chat. `permission_denied` for anything that is not a live code
        of this chat, `approval_expired` for one that ran out, `rate_limited` while locked."""
        return self._book.redeem(binding, code, count_wrong=count_wrong, answer=answer).payload

    # --- the item layer: a request decided from any interface (H1b) ---

    def held(
        self, owner_id: str, now: datetime | None = None
    ) -> tuple[HeldItem[DisconnectRequest], ...]:
        return self._book.held(owner_id, now)

    def take(
        self, owner_id: str, item_id: str, digest: str, *, decider: str, answer: str = "yes"
    ) -> DisconnectRequest:
        """Decide one request by its item ID (bound to the owner and the digest `disconnect:{key}`);
        it is removed from the book first. The caller then calls `disconnect`."""
        return self._book.take(owner_id, item_id, digest, decider=decider, answer=answer).payload

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        return self._book.decided(owner_id, item_id)

    def discard(self, owner_id: str, item_id: str, digest: str) -> bool:
        return self._book.discard(owner_id, item_id, digest)

    def purge(self, owner_id: str, drop: Callable[[HeldItem[DisconnectRequest]], bool]) -> int:
        return self._book.purge(owner_id, drop)

    # --- the effect ---------------------------------------------------------------------------

    def disconnect(self, ctx: TrustedContext, request: DisconnectRequest) -> Disconnected:
        """Revoke the connection. Jobs are cancelled by the repository in the same transaction."""
        now = self._clock.now()
        current = self._store.connections.get_connection(ctx, ConnectionId(request.connection_id))
        if current is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "that source is not connected")
        if current.state is not ConnectionState.REVOKED:
            self._store.connections.set_connection_state(
                ctx, current.connection_id, ConnectionState.REVOKED, now
            )
        if current.provider == WHATSAPP_PROVIDER and self._whatsapp_folder is not None:
            # Chat names are personal display data kept only for the owner's picker: they go
            # with the connection.
            ChatNames(self._whatsapp_folder).erase()
            for name in (OWN_IDENTITY_FILE_NAME, OWN_IDENTITY_FILE_NAME + ".partial"):
                with contextlib.suppress(OSError):
                    (self._whatsapp_folder / name).unlink(missing_ok=True)
        return Disconnected(request.key, request.label, self.google_signin_removable(ctx))

    def google_signin_removable(self, ctx: TrustedContext) -> bool:
        """True when a Google sign-in is stored and both Google sources are disconnected."""
        if self._secrets is None:
            return False
        for provider in GOOGLE_PROVIDERS:
            rows = self._store.connections.list_connections(ctx, provider=provider)
            if not rows or rows[-1].state is not ConnectionState.REVOKED:
                return False
        try:
            return self._secrets.get(REFRESH_TOKEN_KEY) is not None
        except PaError:
            return False

    def remove_google_signin(self, ctx: TrustedContext) -> None:
        """Delete the refresh token and the granted scopes, only while both Google sources are
        disconnected. The owner's yes is the caller's job; this refuses anything else."""
        if self._secrets is None or not self.google_signin_removable(ctx):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "both Google sources must be disconnected first"
            )
        for name in (REFRESH_TOKEN_KEY, GRANTED_SCOPES_KEY):
            self._secrets.delete(name)


def binding_for(owner_id: str, channel: str, chat_id: str) -> Binding:
    """The binding of a request, from transport facts only (never from message text)."""
    return Binding(owner_id=owner_id, channel=channel, chat_ref=chat_id)
