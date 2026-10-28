"""The John AI command line: presentation only (slice D11.2).

The package draws what the services already know. It adds no behaviour of its own: the session
sends the same owner commands as Telegram through the same router, with the owner taken from the
local transport, and every screen shows counts, short IDs, states and times, never source content
(except task titles in the session's own `/tasks` and `/why`; see
`docs/delivery/john-cli-design.md`).
"""
