"""AD-30 5.2: only the owner's own chat turn may change the calendar without the exact approval
line, and only a few modules may say so.

Policy revision 3 makes `ProposalOrigin.OWNER_CHAT` unlock the direct and confirm-token modes, and
the confirmation functions decide an action. The service checks the context it is given
(`TrustedContext` is sealed), but a context is easy to obtain in a module that should never act as
the owner. This test is the second wall: it reads the source and fails when a module outside the
allowlist below names the origin, issues or answers a confirmation, or records an approval.

I chose the allowlist over a sealed `OwnerTurn` value minted by the transport: a sealed value only
helps if every future caller is forced through it, and the allowlist already forces review of any
new caller in the commit that adds it. Revisit if the list grows past a handful of modules.

What is covered, by name in the module's syntax tree:
  - `ProposalOrigin.OWNER_CHAT`;
  - `issue_confirmation`, `issue_proposal_button` (the button of a background proposal, D4.17d),
    `consume_confirmation`, `decline_confirmation`;
  - a call `<something named *approval*>.record(...)`, which is `ApprovalService.record`.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PA = Path(__file__).resolve().parents[2] / "src" / "pa"

# The actions package is the mechanism itself.
ALLOWED_PREFIXES = ("actions/",)
# Modules that decide on the owner's behalf, one reason each. The transport's button handling is
# D4.17a and its two modules are named for real below; the chat agent's tools (D4.17b) are still
# planned names. A name here that has no file yet costs nothing, and a file that appears elsewhere
# has to be added here on purpose.
ALLOWED_MODULES: dict[str, str] = {
    "channel/commands.py": "the exact /approve and /deny commands (ApprovalService.record)",
    "channel/inbound.py": "the owner's chat messages (D4.17 calendar tools)",
    "channel/held_changes.py": "the confirmation desk: a held change decided from the app or "
    "the terminal; a calendar write is answered through `answer_confirmation_here` (H1b-C)",
    "appserver/approve.py": "the app's approval routes: the exact approval of a background "
    "proposal with a spent app code, and its deny (`approve_exact_by_code`, `deny_exact_here`; "
    "H1b-D)",
    "channel/tap_handler.py": "a tap on a confirm or cancel button: consume or decline the "
    "confirmation, from the paired owner's own chat (D4.17a)",
    "channel/confirmations.py": "puts a confirmation to the owner: the Telegram buttons and the "
    "terminal y/N prompt issue, consume and decline it (D4.17a)",
    "agents/chat_tools.py": "the D4.17 chat agent's tool functions",
    "agents/chat.py": "the D4.17 chat agent",
    "cli/ask.py": "the owner's `john ask` (D4.17)",
    "cli/session.py": "the owner's `john` session (D4.17)",
    "cli/local_channel.py": "the owner's local CLI channel (approve, deny, reissue)",
}
# Never, whatever a later change thinks: these run without the owner in the loop, or are the
# evaluated pipeline, or read third-party text as their whole job.
FORBIDDEN_PREFIXES = (
    "ingest/",
    "evaluation/",
    "obligations/",
    "workflows/",
    "connectors/",
    "skills/",
    "browser/",
    "web/",
    "mcp_servers/",
    "action_workflows/",  # learned workflows decide nothing for the owner (AD-35)
    "memory/",
    "db/",
    "core/",
)
FORBIDDEN_MODULES = (
    "agents/handoff.py",  # the specialist's hand-off
    "agents/runtime.py",  # the specialist and triage runtime
    "ops/runtime.py",
    "ops/prepare.py",
    "ops/worker.py",
)
CONFIRMATION_NAMES = {
    "issue_confirmation",
    "issue_proposal_button",
    "consume_confirmation",
    "decline_confirmation",
    "approve_exact_by_code",
    "answer_confirmation_here",
    "deny_exact_here",
}


def uses(tree: ast.Module) -> set[str]:
    """What the module does that needs the allowlist, as short labels."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "OWNER_CHAT"
            and isinstance(node.value, ast.Name)
            and node.value.id == "ProposalOrigin"
        ):
            found.add("ProposalOrigin.OWNER_CHAT")
        if isinstance(node, ast.Attribute) and node.attr in CONFIRMATION_NAMES:
            found.add(node.attr)
        if isinstance(node, ast.Name) and node.id in CONFIRMATION_NAMES:
            found.add(node.id)
        if isinstance(node, ast.alias) and node.name in CONFIRMATION_NAMES:
            found.add(node.name)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "record"
            and "approval" in ast.unparse(node.func.value).lower()
        ):
            found.add("ApprovalService.record")
    return found


def users() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for path in sorted(PA.rglob("*.py")):
        relative = path.relative_to(PA).as_posix()
        found = uses(ast.parse(path.read_text(encoding="utf-8")))
        if found:
            result[relative] = found
    return result


def test_only_the_allowlisted_modules_decide_for_the_owner() -> None:
    stray = {
        module: sorted(found)
        for module, found in users().items()
        if module not in ALLOWED_MODULES and not module.startswith(ALLOWED_PREFIXES)
    }
    assert not stray, (
        f"these modules use the owner's authority and are not on the allowlist: {stray}. "
        "Add a module to ALLOWED_MODULES with its reason, in the commit that adds the use."
    )


def test_the_allowlist_never_includes_a_forbidden_module() -> None:
    for module in ALLOWED_MODULES:
        assert not module.startswith(FORBIDDEN_PREFIXES), module
        assert module not in FORBIDDEN_MODULES, module
    assert not any(prefix in ALLOWED_PREFIXES for prefix in FORBIDDEN_PREFIXES)


@pytest.mark.parametrize("module", sorted(users()))
def test_no_forbidden_module_uses_it(module: str) -> None:
    assert not module.startswith(FORBIDDEN_PREFIXES), module
    assert module not in FORBIDDEN_MODULES, module


def test_today_only_the_mechanism_the_approval_command_the_chat_tools_and_the_taps_use_it() -> None:
    """The chat agent's tool module proposes as the owner's chat turn and opens and settles a
    confirmation (D4.17b); the transport's confirmation surfaces spend it (D4.17a). The runtime,
    the compose path, the context pack and the agent itself never name any of it."""
    assert set(users()) == {
        "actions/policy.py",
        "actions/proposals.py",
        "agents/chat_tools.py",
        "appserver/approve.py",
        "channel/commands.py",
        "channel/confirmations.py",
        "channel/held_changes.py",
        "channel/tap_handler.py",
    }


def test_the_transport_modules_never_name_the_owner_chat_origin() -> None:
    """A button handler consumes a confirmation; it never creates an owner-chat proposal."""
    for module in ("channel/tap_handler.py", "channel/confirmations.py", "channel/telegram.py"):
        found = uses(ast.parse((PA / module).read_text(encoding="utf-8")))
        assert "ProposalOrigin.OWNER_CHAT" not in found, module


def test_the_checker_sees_each_way_in() -> None:
    cases = {
        "x = ProposalOrigin.OWNER_CHAT": "ProposalOrigin.OWNER_CHAT",
        "approvals.consume_confirmation(ctx, t, now)": "consume_confirmation",
        "from pa.actions.approvals import issue_confirmation": "issue_confirmation",
        "approvals.issue_proposal_button(ctx, a, now)": "issue_proposal_button",
        "self._approvals.record(ctx, decision, now)": "ApprovalService.record",
        "ApprovalService(store).record(ctx, d, now)": "ApprovalService.record",
        "decline_confirmation(ctx, t, now)": "decline_confirmation",
    }
    for source, label in cases.items():
        assert label in uses(ast.parse(source)), source
    # Ordinary uses of the words are not flagged.
    quiet = "TrustedChannel.OWNER_CHAT\nlog.record(x)\nstore.events.record_source_event(a)\n"
    assert uses(ast.parse(quiet)) == set()
