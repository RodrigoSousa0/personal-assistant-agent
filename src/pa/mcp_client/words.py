"""The owner-facing sentences for the read gate's answers, written once (design 4.5).

The shell card, the tool table and the detail screen all take their clause from here, so a refusal
reads the same everywhere. The only dynamic part is a word from the gate's own lists (`set`, `url`,
`path`), never a third party's text.
"""

from __future__ import annotations

__all__ = ["ONLY_READ", "failure_sentence", "refusal_clause", "refusal_short"]

ONLY_READ = "Tools from other programs may only read."

_FILE = frozenset(["path", "file", "filename", "filepath", "dir", "directory", "folder"])
_PERSON = frozenset(["to", "cc", "bcc", "recipient", "recipients", "email", "phone", "idn-email"])
_CODE = frozenset(["cmd", "command", "exec", "script", "shell", "code", "sql"])


def refusal_clause(refusal: str | None, token: str | None) -> str:
    """The clause after `John AI will not turn on <tool>:` (no final full stop)."""
    word = token or ""
    match refusal:
        case "changes_by_name":
            return f"it looks like it changes something (its name says {word})"
        case "changes_by_hint":
            return "the program says it changes things"
        case "takes_address":
            if word in _FILE:
                return f"it takes a file or folder ({word})"
            if word in _PERSON:
                return f"it takes a recipient ({word})"
            if word in _CODE:
                return f"it takes a command or code ({word})"
            return f"it takes a web address ({word})"
        case "complex_input":
            return "its input is more than plain words and numbers"
        case "too_large":
            return "its description is too large"
        case "duplicate_name":
            return "two of its tools have the same name"
        case "bad_name":
            return "its name is not one John AI accepts"
    return "it is not allowed"


def refusal_short(refusal: str | None, token: str | None) -> str:
    """The same reason for a table cell: `never: <this>`."""
    if refusal == "changes_by_name":
        return "it looks like it changes something"
    return refusal_clause(refusal, token)


_FAILURES = {
    "busy": "{server} is busy",
    "no_start": "{server} did not start",
    "start_timeout": "{server} did not start in time",
    "list_failed": "{server} could not list its tools",
    "list_timeout": "{server} did not list its tools in time",
    "no_answer": "{server} did not answer",
    "answer_timeout": "{server} did not answer in time",
    "changed": "{server} changed since you added it; nothing starts until you review it",
    "tool_changed": ("{tool} changed since you turned it on; it is off until you review it"),
    "no_keyring": "John AI cannot reach the secret store that holds a secret of {server}",
    "no_credential": "a secret of {server} is missing from the secret store",
}


def failure_sentence(reason: str, server: str, tool: str = "") -> str:
    """The shell's sentence for an `McpError` reason (no final full stop)."""
    template = _FAILURES.get(reason, "{server} could not be used")
    return template.format(server=server, tool=tool)
