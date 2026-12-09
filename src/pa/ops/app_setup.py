"""The setup ports of the app (AD-40 rule 2, APP-7b): the CLI's own service functions behind the
`pa.appserver.setup.SetupPorts` methods.

The app server may not import provider, shell, keyring or MCP code, so `john run` builds this one
object and hands it in. Each method is the work of one CLI command without its prompts: the
question the CLI asks is the app's confirmation card (the route holds the change first), and a
step the CLI refuses while `john run` holds the database stays refused here (replacing a Telegram
owner or bot token). Nothing here returns or logs a secret; refusals are `PaError` with
code-written text.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from pa.core.clock import Clock
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.config import HOSTED_KEY_NAME, ModelProvider, Settings
from pa.ops.secrets import SecretStore

if TYPE_CHECKING:
    from pa.channel.held_changes import ConfirmationDesk
    from pa.channel.pairing_requests import PendingRequest
    from pa.channel.telegram import TelegramPairingBackend
    from pa.mcp_client.service import McpService, PreparedAdd
    from pa.ops.install import InstallHost
    from pa.ops.service import ServiceHost
    from pa.ops.source_admin import SourceActions
    from pa.ops.sources import ChatRow

Emit = Callable[[str], None]
PAIR_TIMEOUT_S = 240.0
PAIR_LINGER_S = 60.0
PROVIDER_KEY = "PA_MODEL_PROVIDER"
SHORT = 7  # commit IDs as `john update` shows them


def _need(secrets: SecretStore | None) -> SecretStore:
    if secrets is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the secret store is unavailable")
    return secrets


class _LineConsole:
    """An onboarding console with no person at it: every line goes to `emit`, every question is
    answered with No (a run without a terminal never answers for the owner)."""

    def __init__(self, emit: Emit) -> None:
        self._emit = emit

    def say(self, text: str, *, kind: str = "text") -> None:
        self._emit(text)

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        return default or ""

    def ask_secret(self, prompt: str) -> str:
        return ""

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        return False

    def step(self, name: str, state: object, detail: str = "") -> None:
        self._emit(f"{name}: {getattr(state, 'value', state)}" + (f": {detail}" if detail else ""))

    def countdown(self, label: str, remaining_s: int) -> None:
        return None


def write_env_value(env_path: Path, key: str, value: str) -> None:
    """Set `key=value` in a `.env`: every line of that key is replaced by one, or the line is
    appended. Other lines (comments, a BOM, CRLF line ends, secrets) are kept byte for byte. The
    file is replaced whole (a temp file beside it, then `os.replace`), so a crash leaves the old
    one. A line break in the key or value would add a setting of its own: refused."""
    if any(c in text for text in (key, value) for c in "\r\n"):
        raise PaError(ErrorCategory.INVALID_INPUT, "a settings line cannot hold a line break")
    try:
        old = env_path.read_bytes() if env_path.is_file() else b""
    except OSError:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the settings file could not be read"
        ) from None
    newline = b"\r\n" if b"\r\n" in old else b"\n"
    line = f"{key}={value}".encode()
    kept: list[bytes] = []
    placed = False
    for raw in old.splitlines(keepends=True):
        name = raw.lstrip(b"\xef\xbb\xbf").split(b"=", 1)[0].strip()
        if name == key.encode():
            if not placed:
                kept.append(line + newline)
                placed = True
            continue
        kept.append(raw)
    if not placed:
        if kept and not kept[-1].endswith(b"\n"):
            kept.append(newline)
        kept.append(line + newline)
    temp = ""
    try:
        handle, temp = tempfile.mkstemp(dir=env_path.parent, prefix=".env-", suffix=".tmp")
        with os.fdopen(handle, "wb") as out:
            out.write(b"".join(kept))
        Path(temp).replace(env_path)
    except OSError:
        if temp:
            Path(temp).unlink(missing_ok=True)
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the settings file could not be written"
        ) from None


def _env_value(env_path: Path, key: str) -> str | None:
    try:
        text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    found = None
    for line in text.splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            found = value.strip().strip("\"'")
    return found


@dataclass
class AppSetup:
    """`SetupPorts` for one running `john run`. `store` is the supervisor's (its only writer);
    `desk` the confirmation desk whose `source_disconnect` items a disconnect makes."""

    settings: Settings
    store: Store
    ctx: TrustedContext
    clock: Clock
    secrets: SecretStore | None
    env_path: Path
    db_path: Path
    desk: ConfirmationDesk | None = None
    service_host: ServiceHost | None = None
    install_host: InstallHost | None = None
    restarter: Callable[[], None] | None = None  # the supervisor's `request_restart`

    # --- onboarding and checks ---

    def onboarding(self) -> list[dict[str, object]]:
        from pa.ops.onboard import onboarding_status, section_titles

        titles = section_titles()
        rows = onboarding_status(
            self.settings, env_path=self.env_path, secrets=self.secrets, clock=self.clock
        )
        # WhatsApp is a section asked for by name only, so the default answer omits it and the
        # screen would offer "Link WhatsApp" for a linked account. Put it before the summary.
        whatsapp = onboarding_status(
            self.settings,
            env_path=self.env_path,
            secrets=self.secrets,
            clock=self.clock,
            sections={"whatsapp"},
        )
        rows = [*rows[:-1], *whatsapp, rows[-1]]
        # A bot that polled a moment ago is set up, whatever a keyring read says here: the screen
        # follows the same proof as the status screen.
        from pa.cli.views import POLL_STALE_AFTER, gather_app_telegram_info

        polled = gather_app_telegram_info(self.settings.data_dir, ()).last_poll_at
        if polled is not None and self.clock.now() - polled <= POLL_STALE_AFTER:
            rows = [
                replace(r, done=True, detail="paired and polling", next_action=None)
                if r.name == "telegram" and not r.done
                else r
                for r in rows
            ]
        return [
            {
                "name": r.name,
                "title": titles.get(r.name, r.name),
                "done": r.done,
                "detail": r.detail,
                "next_action": r.next_action,
                "required": r.required,
            }
            for r in rows
        ]

    def run_section(self, name: str, emit: Emit) -> int:
        from pa.ops.onboard import OnboardSeams, run_onboard

        seams = OnboardSeams(secrets=self.secrets, clock=self.clock, env_path=self.env_path)
        return run_onboard(name, non_interactive=True, console=_LineConsole(emit), seams=seams)

    def doctor(self, load: bool, emit: Emit) -> dict[str, object]:
        from pa.ops.doctor import Status, has_failures, run_checks

        checks = run_checks(self.settings, load=load, db_path=self.db_path, secrets=self.secrets)
        return {
            "ok": not has_failures(checks),
            "checks": [
                {"name": c.name, "ok": c.status is not Status.FAIL, "detail": c.detail}
                for c in checks
            ],
        }

    # --- Google ---

    def google_client(self, path: str) -> str:
        from pa.connectors.google_auth import import_client

        return import_client(Path(path).expanduser(), _need(self.secrets))

    def google_consent(self, replace_account: bool, emit: Emit) -> dict[str, object]:
        from pa.connectors.google_auth import PRINCIPAL_KEY, run_google_command
        from pa.connectors.google_auth import _mask as mask_account  # the CLI's own masking

        store = _need(self.secrets)
        owner = self.settings.run_owner
        have_db = self.db_path.is_file() and bool(owner)
        args = argparse.Namespace(
            google_command="consent",
            db=self.db_path if have_db else None,
            owner=owner if have_db else None,
            # The owner's explicit say-so, as `--replace-recorded-account`; the command still
            # replaces only an account whose every connection is forgotten in this database.
            replace_recorded_account=replace_account,
        )
        # `confirm=None`: no person answers a y/N here, so a dead sign-in is refused, not cleared.
        code = run_google_command(args, emit, secret_store=store, confirm=None)
        principal = store.get(PRINCIPAL_KEY) if code == 0 else None
        return {"ok": code == 0, "account": None if principal is None else mask_account(principal)}

    # --- WhatsApp ---

    def whatsapp_pair(self, emit: Emit, show_qr: Callable[[str], None]) -> int:
        from pa.connectors.neonize_bridge import run_whatsapp_pair_command

        return run_whatsapp_pair_command(
            self.settings.data_dir,
            emit,
            timeout_s=PAIR_TIMEOUT_S,
            linger_s=PAIR_LINGER_S,
            settings=self.settings,
            render_qr=lambda payload: show_qr(payload.decode("utf-8", "replace")),
        )

    @staticmethod
    def _chat(row: ChatRow) -> dict[str, object]:
        return {
            "id": row.ref,
            "name": row.name,
            "kind": "group" if row.is_group else "person",
            "excluded": row.excluded,
        }

    def whatsapp_chats(self) -> list[dict[str, object]]:
        from pa.ops.sources import chat_rows

        return [self._chat(row) for row in chat_rows(self.settings.data_dir, self.clock)]

    def whatsapp_chat(self, chat: str) -> dict[str, object]:
        from pa.ops.sources import resolve_chat

        return self._chat(resolve_chat(self.settings.data_dir, chat))

    def whatsapp_exclude(self, chat: str, excluded: bool) -> dict[str, object]:
        from pa.ops.sources import set_chat_excluded

        return self._chat(set_chat_excluded(self.settings.data_dir, chat, excluded))

    def whatsapp_erase(self, chat: str) -> str:
        from pa.ops.sources import resolve_chat
        from pa.web.cli import chat_refs, exclude_and_erase

        row = resolve_chat(self.settings.data_dir, chat)
        lines: list[str] = []
        refs = chat_refs(self.store, self.ctx, row)
        finished = exclude_and_erase(
            self.store, self.ctx, self.settings.data_dir, row, refs, lines.append
        )
        if not finished:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the erasure did not finish")
        return "\n".join(lines)

    # --- Telegram ---

    def _telegram(self) -> TelegramPairingBackend:
        from pa.channel.telegram import TelegramEnvironment, TelegramPairingBackend

        env = TelegramEnvironment(
            data_dir=self.settings.data_dir,
            mode=self.settings.mode,
            secrets=_need(self.secrets),
            clock=self.clock,
        )
        owner = self.settings.run_owner
        return TelegramPairingBackend(
            env,
            db=self.db_path if self.db_path.is_file() else None,
            owner=OwnerId(owner) if owner else None,
        )

    def telegram_pairing(self) -> dict[str, object]:
        from pa.cli.render import mask_id
        from pa.cli.theme import ASCII

        backend = self._telegram()
        now = self.clock.now()
        # `code` is always null: the owner types the code the bot sent to their own phone, so a
        # stranger's request can never be approved by copying what this screen shows.
        requests = [
            {
                "code": None,
                "name": mask_id(r.user_id, ASCII),
                "asked_at": r.asked_at.isoformat(),
                "expires_at": r.expires_at.isoformat(),
            }
            for r in backend.pending(now)
        ]
        bound = backend.bound_user()
        return {
            "requests": requests,
            "paired": None if bound is None else mask_id(bound, ASCII),
            # Whether a bot exists to send requests to (a stored token of the right shape, never
            # the token): without one the screen names the setup step, not "send the bot".
            "bot": self._bot_token_stored(),
        }

    def _bot_token_stored(self) -> bool:
        from pa.channel.telegram import TOKEN_KEY, TOKEN_SHAPE

        try:
            token = _need(self.secrets).get(TOKEN_KEY)
        except PaError:
            return True  # an unreadable store: the pairing read reports that, not this flag
        return bool(token) and TOKEN_SHAPE.fullmatch(token) is not None

    def _request(self, code: str) -> tuple[TelegramPairingBackend, PendingRequest]:
        import hmac

        backend = self._telegram()
        wanted = code.strip().upper().encode("utf-8")
        found = next(
            (
                r
                for r in backend.pending(self.clock.now())
                if hmac.compare_digest(r.code.encode("utf-8"), wanted)
            ),
            None,
        )
        if found is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no pairing request has that code")
        return backend, found

    def telegram_request(self, code: str) -> dict[str, object]:
        from pa.cli.render import mask_id
        from pa.cli.theme import ASCII

        backend, request = self._request(code)
        bound = backend.bound_user()
        bot = backend.bot_username
        return {
            "name": mask_id(request.user_id, ASCII),
            "bot": f"@{bot}" if bot else None,
            "bound_other": bound is not None and bound != request.user_id,
        }

    def telegram_approve(self, code: str) -> str:
        backend, request = self._request(code)
        bound = backend.bound_user()
        if bound == request.user_id:
            return "Already paired with this account."
        # `replace=False` always: the running assistant keeps the owner it read at start, so
        # replacing one is the terminal's, with `john run` stopped (`john pairing approve`).
        backend.approve(request, replace=False, now=self.clock.now())
        return "Paired. This account can now control John AI from Telegram."

    # --- secrets and MCP ---

    def store_secret(self, name: str, value: str) -> None:
        store = _need(self.secrets)
        if name == "telegram_token":
            from pa.channel.telegram import TOKEN_KEY, TOKEN_SHAPE

            if not TOKEN_SHAPE.fullmatch(value):
                raise PaError(ErrorCategory.INVALID_INPUT, "that is not a bot token")
            if store.get(TOKEN_KEY) is not None:
                # The running channel keeps the token it opened with: changing it is the
                # terminal's (`john onboard telegram`, with `john run` stopped).
                raise PaError(ErrorCategory.PERMISSION_DENIED, "a bot token is already stored")
            store.set(TOKEN_KEY, value)
            return
        from pa.ops.onboard import plausible_key

        if not plausible_key(value):
            raise PaError(ErrorCategory.INVALID_INPUT, "that does not look like a key")
        if name == "claude_key":
            store.set(HOSTED_KEY_NAME, value)
        elif name == "tavily_key":
            from pa.web.search import KEY_NAME

            store.set(KEY_NAME, value)
        else:
            from pa.mcp_client.launch import check_server_name
            from pa.mcp_client.registry import secret_key

            _, server, variable = name.split(":", 2)
            if not check_server_name(server):
                raise PaError(ErrorCategory.INVALID_INPUT, "not a server name")
            store.set(secret_key(server, variable), value)

    def _mcp(self) -> McpService:
        from pa.mcp_client.service import McpService

        return McpService(
            self.store, self.clock, data_dir=self.settings.data_dir, secrets=self.secrets
        )

    def _prepare(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> tuple[McpService, PreparedAdd]:
        from pa.mcp_client.launch import LaunchRefusal
        from pa.mcp_client.service import AddRefusal

        service = self._mcp()
        try:
            prepared = service.prepare_add(self.ctx, name, argv, env=env, secret_env=secret_env)
        except (LaunchRefusal, AddRefusal) as refusal:
            raise PaError(ErrorCategory.INVALID_INPUT, f"refused ({refusal.code})") from None
        return service, prepared

    def mcp_plan(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> dict[str, object]:
        _, prepared = self._prepare(name, argv, env, secret_env)
        plan = prepared.plan
        return {
            "command": subprocess.list2cmdline([plan.program, *plan.args]),
            "folder": str(prepared.folder),
            "unpinned": plan.unpinned_launcher is not None,
        }

    def mcp_add(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> str:
        from pa.mcp_client.registry import secret_key

        service, prepared = self._prepare(name, argv, env, secret_env)
        values: dict[str, str] = {}
        for key in prepared.secret_env:
            value = _need(self.secrets).get(secret_key(name, key))
            if not value:
                raise PaError(ErrorCategory.INVALID_INPUT, "store each secret first")
            values[key] = value
        discovery = service.start_for_add(prepared, values)
        service.finish_add(self.ctx, prepared, values, discovery)
        return f"Added {name}. Every tool is off until you turn it on."

    # --- settings ---

    def _saved_provider(self) -> str:
        """The provider the next start will read: the process environment wins over `.env`."""
        saved = os.environ.get(PROVIDER_KEY) or _env_value(self.env_path, PROVIDER_KEY)
        return saved or self.settings.model_provider.value

    def settings_view(self) -> dict[str, object]:
        from pa.ops.onboard import home_airport

        active = self.settings.model_provider
        hosted = active is ModelProvider.ANTHROPIC
        return {
            "home_airport": home_airport(self.settings),
            "provider": self._saved_provider(),
            "active_provider": active.value,
            "model": self.settings.claude_model if hosted else self.settings.agent_model,
            "claude_key_stored": self.secrets is not None
            and bool(self.secrets.get(HOSTED_KEY_NAME)),
        }

    def set_home_airport(self, code: str) -> str:
        from pa.channel.telegram import load_binding, telegram_connection_id
        from pa.memory.travel_preferences import TravelPreferences

        binding = load_binding(_need(self.secrets))
        if binding is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "pair Telegram first")
        TravelPreferences(
            self.store,
            self.clock,
            control_connection_id=telegram_connection_id(binding.bot_id),
            control_chat_id=str(binding.chat_id),
        ).set_departure_airport(self.ctx, code)
        return f"Home airport saved: {code}."

    def set_provider(self, provider: str) -> bool:
        """Save the provider for the next start; True when that differs from the running one (a
        restart makes it take effect). Never a live swap or a fallback (AD-34)."""
        chosen = ModelProvider(provider)
        pinned = os.environ.get(PROVIDER_KEY)
        if pinned is not None and pinned != chosen.value:
            # The process environment wins over `.env`: saving there would change nothing.
            raise PaError(ErrorCategory.PERMISSION_DENIED, "PA_MODEL_PROVIDER is set outside .env")
        if chosen is ModelProvider.ANTHROPIC and not (
            self.secrets is not None and self.secrets.get(HOSTED_KEY_NAME)
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "add your Claude key first")
        write_env_value(self.env_path, PROVIDER_KEY, chosen.value)
        return chosen is not self.settings.model_provider

    def restart(self) -> None:
        if self.restarter is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "this process cannot restart itself")
        self.restarter()

    def hosted_disclosure(self) -> list[str]:
        from pa.ops.onboard import claude_disclosure

        return list(claude_disclosure(self.settings, self.env_path))

    # --- sources ---

    def recheck_mail(self, emit: Emit) -> dict[str, object]:
        import anyio

        from pa.ops.mail_filter import RecheckResult, recheck_stored_bulk
        from pa.ops.sources import HttpGoogleApis, google_account_matches

        secrets = self.secrets
        if secrets is None or self.settings.mode is not RuntimeMode.PERSONAL:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "there is no Gmail sign-in here")
        gmail = [
            c
            for c in self.store.connections.list_connections(self.ctx, provider="gmail")
            if google_account_matches(secrets, c)
        ]
        if not gmail:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "Gmail is not connected")
        apis = HttpGoogleApis(secrets, clock=self.clock)

        async def run() -> RecheckResult:
            try:
                return await recheck_stored_bulk(
                    self.store, self.ctx, apis.gmail(), now=self.clock.now
                )
            finally:
                await apis.aclose()

        result = anyio.run(run)
        emit(
            f"{result.checked} messages checked, {result.retracted} bulk messages removed "
            f"({result.api_calls} Gmail reads, no bodies fetched)."
        )
        if result.stopped_rate_limited:
            emit("Google asked for fewer reads; run it again later.")
        return {"ok": True, "removed": result.retracted}

    def _actions(self) -> SourceActions:
        if self.desk is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no confirmation desk")
        return self.desk.tools.actions

    def disconnect(self, source: str) -> tuple[str, str]:
        from pa.memory.conversation import APP_CHAT_ID
        from pa.ops.source_admin import binding_for

        # The same item `/tools disconnect` makes, bound as the app's commands are.
        binding = binding_for(str(self.ctx.owner_id), "cli", APP_CHAT_ID)
        issued, _ = self._actions().request(self.ctx, source, binding)
        return issued.item_id, f"disconnect:{source}"

    def disconnect_and_sign_out(self, source: str) -> str:
        """Disconnect a Google source as the desk's item does, then remove the stored sign-in if
        both Google sources are now disconnected (the owner asked for both on one card)."""
        actions = self._actions()
        done = actions.disconnect(self.ctx, actions.find(self.ctx, source))
        if not done.google_signin_removable:
            return (
                f"{done.label} is disconnected. The Google sign-in stays: one source still uses it."
            )
        actions.remove_google_signin(self.ctx)
        return f"{done.label} is disconnected and the Google sign-in was removed."

    # --- the Windows service ---

    def _service(self) -> ServiceHost:
        from pa.ops.service import ServiceHost

        return self.service_host if self.service_host is not None else ServiceHost()

    def _service_call[T](self, fn: Callable[[ServiceHost], T]) -> T:
        from pa.ops.service import PROBLEM_SUMMARY, ServiceError

        try:
            return fn(self._service())
        except ServiceError as exc:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, PROBLEM_SUMMARY[exc.problem]) from None

    def service_status(self) -> dict[str, object]:
        from pa.ops.service import read_status

        if not self._service().supported:
            return {"installed": False, "state": "unsupported"}
        status = self._service_call(read_status)
        if not status.installed:
            state = None
        elif status.ours is False:
            state = "not_ours"
        elif status.running:
            state = "running"
        elif status.enabled is False:
            state = "disabled"
        elif status.target_exists is False:
            state = "missing_program"
        else:
            state = "ready"
        return {"installed": status.installed, "state": state}

    def service_plan(self) -> str:
        from pa.ops.service import build_spec

        return self._service_call(lambda h: build_spec(h, str(self.settings.data_dir)).command)

    def service_install(self) -> str:
        from pa.ops.service import install

        done = self._service_call(lambda h: install(h, str(self.settings.data_dir)))
        return "Autostart replaced." if done.updated else "John AI starts when you sign in."

    def service_uninstall(self) -> str:
        from pa.ops.service import uninstall

        removed = self._service_call(uninstall)
        return "Autostart removed." if removed else "There was no autostart to remove."

    # --- backups, update, memory ---

    def backup_create(self, emit: Emit) -> dict[str, object]:
        from pa.ops.backup import create_backup

        created = create_backup(
            self.store,
            self.settings.data_dir / "backups",
            now=self.clock.now(),
            keep=self.settings.run_backup_keep,
        )
        emit(f"pruned {len(created.pruned)} older backup(s)")
        checked = self.backup_verify(str(created.path), emit)
        return {"ok": True, "path": str(created.path), "verified": bool(checked["ok"])}

    def backup_verify(self, path: str, emit: Emit) -> dict[str, object]:
        from pa.ops.backup import verify_backup
        from pa.ops.deletion_manifest import MANIFEST_FILE_NAME, open_deletion_manifest

        manifest = None
        try:
            manifest = open_deletion_manifest(
                self.settings.data_dir / MANIFEST_FILE_NAME, _need(self.secrets), read_only=True
            )
        except PaError as exc:
            emit(f"warning: deletion manifest not checked ({exc.failure.message})")
        try:
            verified = verify_backup(Path(path).expanduser(), deletion_manifest=manifest)
        except PaError as exc:
            # The verifier's own fixed sentences ("the backup file does not exist", a hash
            # mismatch): the answer to the question, not a failure of the job.
            return {"ok": False, "detail": exc.failure.message}
        detail = f"hash, integrity and schema {verified.record.schema_version} verified"
        for warning in verified.warnings:
            emit(f"warning: {warning}")
        return {"ok": True, "detail": detail}

    def _update(self, check_only: bool) -> dict[str, object]:
        from pa.ops.install import InstallHost, update

        host = self.install_host if self.install_host is not None else InstallHost()
        result = update(host, check_only=check_only)
        current = (result.before or "")[:SHORT] or None
        newer = (result.after or "")[:SHORT] or None
        return {
            "ok": result.problem is None,
            "problem": None if result.problem is None else result.problem.value,
            "branch": result.branch,
            "current": current,
            "available": newer if result.behind and newer != current else None,
            "updated": result.reinstalled,
        }

    def update_check(self) -> dict[str, object]:
        return self._update(True)

    def update_apply(self, emit: Emit) -> dict[str, object]:
        result = self._update(False)
        if result["updated"]:
            emit("John AI is updated. Restart it (john run) to finish the update.")
        return result

    def memory_export(self) -> str:
        from pa.ops.memory_view import MemoryView

        return MemoryView(self.store, self.clock).markdown(self.ctx)


__all__ = ["AppSetup", "write_env_value"]
