"""The one table of setup commands (D4.17f, E5).

`john status`, `john doctor` and the chat agent's context pack all tell the owner which command
connects what. They used to type those commands out by hand, and the model, which had only its
memory to go on, suggested `john onboard --flow advanced` where status said `john onboard google`
and invented `john telegram pair` steps. Now each command is written once, here, and a test reads
the real command-line parser to prove it exists.

`from_chat` says whether the step can be done from the chat itself. Connecting a source cannot:
it is a browser sign-in, a QR code or a bot token, and a secret is never typed into a chat. The
pack states that, so the model does not offer to do it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SetupStep:
    name: str
    command: str
    from_chat: bool = False


SETUP_STEPS: dict[str, SetupStep] = {
    "google": SetupStep("google", "john onboard google"),
    "telegram": SetupStep("telegram", "john onboard telegram"),
    "whatsapp": SetupStep("whatsapp", "john whatsapp pair"),
    "travel": SetupStep("travel", "john onboard travel"),
    "web": SetupStep("web", "john onboard web"),
}

# Which step connects each kind of source the pack names.
STEP_OF_SOURCE: dict[str, str] = {
    "calendar": "google",
    "email": "google",
    "whatsapp": "whatsapp",
    "telegram": "telegram",
}


# What a status row says where the cause is the provider's limit or an outage: there is no command
# to run, so none is shown (a rate limit once sent the owner to `john onboard google`).
RETRIES_ON_ITS_OWN = "Nothing to do: John AI retries on its own."
RETRIES_COMPACT = "Nothing to do: John AI retries."


def command_for_source(kind: str) -> str:
    """The command that connects a source kind (`calendar`, `email`, `whatsapp`, `telegram`)."""
    return SETUP_STEPS[STEP_OF_SOURCE[kind]].command


# Demo mode never connects a Google account (`john onboard google` refuses), so the action that
# connects one there is leaving demo mode.
DEMO_ACCOUNTS_FIX = "set PA_MODE=personal in .env"


def fix_copy(name: str) -> str:
    """The command as `john status` writes it, in backticks, for a step of the table."""
    return f"`{SETUP_STEPS[name].command}`"


__all__ = [
    "DEMO_ACCOUNTS_FIX",
    "RETRIES_COMPACT",
    "RETRIES_ON_ITS_OWN",
    "SETUP_STEPS",
    "STEP_OF_SOURCE",
    "SetupStep",
    "command_for_source",
    "fix_copy",
]
