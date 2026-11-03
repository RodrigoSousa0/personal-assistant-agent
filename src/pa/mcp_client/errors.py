"""One typed error for an MCP operation that could not be done, with a reason code.

The message is a fixed literal and is never shown to the owner as written (it is not
`owner_visible`): the shell commands turn `reason` and the server's name into a sentence
(`pa.mcp_client.words.failure_sentence`), so nothing a third party wrote and nothing interpolated
reaches an owner channel through the error text.
"""

from __future__ import annotations

from pa.core.results import ErrorCategory, PaError

__all__ = ["McpError"]


class McpError(PaError):
    """`reason` is one of: `busy`, `no_start`, `start_timeout`, `list_failed`, `list_timeout`,
    `no_answer`, `answer_timeout`, `changed` (the program or its script is a different file),
    `tool_changed` (the tool's description changed since the owner turned it on),
    `no_keyring`, `no_credential`."""

    def __init__(
        self, category: ErrorCategory, reason: str, server: str = "", tool: str = ""
    ) -> None:
        super().__init__(category, "an MCP server operation was not done")
        self.reason = reason
        self.server = server
        self.tool = tool
