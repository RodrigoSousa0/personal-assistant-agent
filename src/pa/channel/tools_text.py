"""The words of the Tools area (D11.7a, design 4.2 to 4.6), English and Portuguese.

Both channels draw from the same `ToolsOverview` entries (`pa.ops.tools_catalog`): the terminal
screens ask for `describe(entry, "en")`, Telegram asks in the transport's language, and a test
proves the two say the same thing from the same entry. Only fixed words live here; the only
dynamic parts are counts, ages, provider and skill names, a command from the setup table and a
bot name. No task title, message body, event title, token or MCP description can reach this text,
because the entries never hold one.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.ops.tools_catalog import Mark, McpServerEntry, SkillEntry, SourceEntry, ToolsOverview

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "What John AI uses:",
        "sources_title": "Sources John AI reads:",
        "mcp_title": "MCP servers John AI may use:",
        "skills_title": "Skills:",
        "mail": "your mail",
        "calendar": "your calendar",
        "chats": "your chats",
        "not_connected": "not connected, so John AI cannot see {what}",
        "disconnected": "disconnected: John AI does not read or use it",
        "paused": "paused",
        "failing": "John AI could not read it",
        "waiting": "connected, waiting for the first read",
        "connected": "connected, read {age} ago",
        "sites": "{n} {noun}, {pages} pages",
        "site": "site",
        "sites_noun": "sites",
        "no_sites": "none yet",
        "search_on": "on: only when you ask",
        "search_off": "off: John AI searches only when you ask",
        "search_no_key": "on, but no Tavily key is saved",
        "paired": "paired",
        "paired_bot": "{bot}, paired",
        "no_telegram": "not set up",
        "web_sites": "Web sites",
        "web_search": "Web search",
        "on_your_computer": "On your computer: {command}",
        "skills_line": "{on} on, {off} off, {john} written by John AI",
        "mcp_builtin": "{name}: built in, {n} tools that only read",
        "mcp_hint": (
            "Adding a server or turning a tool on happens only on your computer: john mcp"
        ),
        "all_good": "Everything you set up works.",
        "attention": "{n} thing(s) need attention.",
        "unseen": "Not connected: {names}.",
        "pause_hint": "/pause <source> stops one, /sources <source> shows one.",
        "unknown_source": "John AI has no source with that name. /sources lists them.",
        "test_ok": "{label}: {n} items can be read now. Nothing was stored.",
        "test_more": "{label}: at least {n} items can be read now. Nothing was stored.",
        "test_refused": "{label} is {why}, so there is nothing to test.",
        "test_failed": "{label} could not be read right now. Nothing was stored.",
        "why_not_connected": "not connected",
        "why_disconnected": "disconnected",
        "why_paused": "paused",
        "disconnect_ask": (
            "This disconnects {label}. John AI stops reading it and stops using what it read; "
            "what it read stays on your computer, unused."
        ),
        "disconnect_code": "To confirm, send: /sources confirm {code}",
        "disconnect_done": (
            "Disconnected {label}. To connect it again, run {command} on your computer."
        ),
        "disconnect_google": (
            "Google sign-in: on your computer, run john sources disconnect {key} "
            "to remove it as well."
        ),
        "nothing_changed": "Nothing changed.",
        "stale_request": (
            "That request is no longer waiting, so nothing changed. "
            "Send /sources disconnect <source> again."
        ),
        "not_waiting": "That code is not waiting. Nothing changed.",
        "connect_local": (
            "Connecting {label} needs your computer: a sign-in or a file only you have. "
            "On your computer, run: {command}"
        ),
        "unknown_server": "John AI has no MCP server with that name. /mcp lists them.",
        "locked": "Too many wrong codes. Wait a few minutes, then ask again.",
        "stops_working": "These skills stop working: {names}.",
        "skills_off_note": "off ({note})",
        "no_key": "no Tavily key yet",
        "mcp_server": "{name}: built in, {n} tools that only read: {tools}",
        "yes": "Yes, disconnect",
        "no": "No",
        "page_sources": "Sources",
        "page_skills": "Skills",
        "page_sites": "Sites",
        "page_web": "Web search",
        "page_mcp": "MCP servers",
        "page_settings": "Settings",
        "settings_text": "Settings are changed on your computer: john onboard",
        "web_text": "Web search: {state}",
    },
    "pt": {
        "title": "O que o John AI usa:",
        "sources_title": "Fontes que o John AI lê:",
        "mcp_title": "Servidores MCP que o John AI pode usar:",
        "skills_title": "Competências:",
        "mail": "o teu correio",
        "calendar": "o teu calendário",
        "chats": "as tuas conversas",
        "not_connected": "não ligado, por isso o John AI não vê {what}",
        "disconnected": "desligado: o John AI não o lê nem o usa",
        "paused": "em pausa",
        "failing": "o John AI não conseguiu ler",
        "waiting": "ligado, à espera da primeira leitura",
        "connected": "ligado, lido há {age}",
        "sites": "{n} {noun}, {pages} páginas",
        "site": "site",
        "sites_noun": "sites",
        "no_sites": "nenhum ainda",
        "search_on": "ligada: só quando pedires",
        "search_off": "desligada: o John AI só pesquisa quando pedires",
        "search_no_key": "ligada, mas sem chave Tavily guardada",
        "paired": "emparelhado",
        "paired_bot": "{bot}, emparelhado",
        "no_telegram": "não configurado",
        "web_sites": "Sites",
        "web_search": "Pesquisa na web",
        "on_your_computer": "No teu computador: {command}",
        "skills_line": "{on} ligadas, {off} desligadas, {john} escritas pelo John AI",
        "mcp_builtin": "{name}: incluído, {n} ferramentas que só leem",
        "mcp_hint": (
            "Adicionar um servidor ou ligar uma ferramenta só se faz no teu computador: john mcp"
        ),
        "all_good": "Tudo o que configuraste funciona.",
        "attention": "{n} coisa(s) precisam de atenção.",
        "unseen": "Não ligado: {names}.",
        "pause_hint": "/pause <fonte> pára uma, /sources <fonte> mostra uma.",
        "unknown_source": "O John AI não tem nenhuma fonte com esse nome. /sources lista-as.",
        "test_ok": "{label}: {n} itens podem ser lidos agora. Nada foi guardado.",
        "test_more": "{label}: pelo menos {n} itens podem ser lidos agora. Nada foi guardado.",
        "test_refused": "{label} está {why}, por isso não há nada a testar.",
        "test_failed": "Não foi possível ler {label} agora. Nada foi guardado.",
        "why_not_connected": "não ligado",
        "why_disconnected": "desligado",
        "why_paused": "em pausa",
        "disconnect_ask": (
            "Isto desliga {label}. O John AI deixa de o ler e de usar o que leu; "
            "o que leu fica no teu computador, sem uso."
        ),
        "disconnect_code": "Para confirmar, envia: /sources confirm {code}",
        "disconnect_done": (
            "{label} desligado. Para o ligar outra vez, corre {command} no teu computador."
        ),
        "disconnect_google": (
            "Sessão Google: no teu computador, corre john sources disconnect {key} "
            "para a remover também."
        ),
        "nothing_changed": "Nada mudou.",
        "stale_request": (
            "Esse pedido já não está à espera, por isso nada mudou. "
            "Envia /sources disconnect <fonte> outra vez."
        ),
        "not_waiting": "Esse código não está à espera. Nada mudou.",
        "connect_local": (
            "Ligar {label} precisa do teu computador: um início de sessão ou um ficheiro só teu. "
            "No teu computador, corre: {command}"
        ),
        "unknown_server": "O John AI não tem nenhum servidor MCP com esse nome. /mcp lista-os.",
        "locked": "Demasiados códigos errados. Espera uns minutos e pede outra vez.",
        "stops_working": "Estas competências deixam de funcionar: {names}.",
        "skills_off_note": "desligada ({note})",
        "no_key": "ainda sem chave Tavily",
        "mcp_server": "{name}: incluído, {n} ferramentas que só leem: {tools}",
        "yes": "Sim, desligar",
        "no": "Não",
        "page_sources": "Fontes",
        "page_skills": "Competências",
        "page_sites": "Sites",
        "page_web": "Pesquisa na web",
        "page_mcp": "Servidores MCP",
        "page_settings": "Definições",
        "settings_text": "As definições mudam-se no teu computador: john onboard",
        "web_text": "Pesquisa na web: {state}",
    },
}


def tag(language: str | None) -> str:
    base = (language or "en").lower().split("-")[0]
    return base if base in TEXT else "en"


def word(phrase: str, language: str | None = None, /, **fields: object) -> str:
    return TEXT[tag(language)][phrase].format(**fields)


def label_of(entry: SourceEntry, language: str | None = None) -> str:
    """The row's name: a proper name for an account, a catalogue word for the web rows."""
    return entry.label or word("web_sites" if entry.key == "sites" else "web_search", language)


def describe(entry: SourceEntry, language: str | None = None) -> str:
    """What the row says after its name, without the fix."""
    code, args = entry.code, entry.args
    if code == "not_connected":
        return word("not_connected", language, what=word(args[0], language))
    if code == "connected":
        return word("connected", language, age=args[0])
    if code == "sites":
        n = int(args[0])
        noun = word("site" if n == 1 else "sites_noun", language)
        return word("sites", language, n=n, noun=noun, pages=args[1])
    if code == "paired" and args:
        return word("paired_bot", language, bot=f"@{args[0]}")
    return word(code, language)


def row_line(entry: SourceEntry, language: str | None = None) -> str:
    return f"{label_of(entry, language)}: {describe(entry, language)}"


def fix_suffix(entry: SourceEntry, language: str | None = None) -> str:
    """` On your computer: <command>` for a row whose fix is a command only the computer runs."""
    if entry.fix is None or entry.fix.startswith("/") or entry.mark is Mark.OK:
        return ""
    return ". " + word("on_your_computer", language, command=entry.fix)


def _skills_summary(skills: Sequence[SkillEntry], language: str | None) -> str:
    on = sum(1 for s in skills if s.on and s.origin != "by_john")
    off = sum(1 for s in skills if not s.on)
    john = sum(1 for s in skills if s.origin == "by_john")
    return word("skills_line", language, on=on, off=off, john=john)


def _mcp_lines(servers: Sequence[McpServerEntry], language: str | None) -> list[str]:
    return [word("mcp_builtin", language, name=s.name, n=len(s.tools)) for s in servers]


def overview_text(ov: ToolsOverview, language: str | None = None) -> str:
    """The `/tools` reply (4.6), without the inline keyboard."""
    lines = [word("title", language)]
    lines += [
        row_line(s, language) + fix_suffix(s, language) for s in ov.sources if s.key != "telegram"
    ]
    lines.append(f"{word('skills_title', language)} {_skills_summary(ov.skills, language)}")
    lines += _mcp_lines(ov.mcp, language)
    return "\n".join(lines)


def sources_text(ov: ToolsOverview, language: str | None = None) -> str:
    lines = [word("sources_title", language)]
    lines += [row_line(s, language) + fix_suffix(s, language) for s in ov.sources]
    lines.append(word("pause_hint", language))
    return "\n".join(lines)


def source_text(entry: SourceEntry, language: str | None = None) -> str:
    return row_line(entry, language) + fix_suffix(entry, language)


def mcp_text(ov: ToolsOverview, language: str | None = None) -> str:
    lines = [word("mcp_title", language)]
    lines += _mcp_lines(ov.mcp, language)
    lines.append(word("mcp_hint", language))
    return "\n".join(lines)


def disconnect_prompt(label: str, language: str | None = None, skills: Sequence[str] = ()) -> str:
    text = word("disconnect_ask", language, label=label)
    if skills:
        text += " " + word("stops_working", language, names=", ".join(skills))
    return text


# The symbol on each hub button (the same on every channel that has buttons) and the page it opens.
HUB_SYMBOLS = (
    ("sources", "\U0001f4e5"),
    ("skills", "\U0001f9e9"),
    ("sites", "\U0001f310"),
    ("web", "\U0001f50e"),
    ("mcp", "\U0001f50c"),
    ("settings", "\u2699\ufe0f"),
)


def hub_legend(language: str | None = None) -> str:
    """What each hub button opens, in words, since the buttons themselves carry symbols only."""
    return " \u00b7 ".join(
        f"{symbol} {word('page_' + page, language)}" for page, symbol in HUB_SYMBOLS
    )


def skills_text(ov: ToolsOverview, language: str | None = None) -> str:
    lines = [word("skills_title", language)]
    for skill in ov.skills:
        note = (
            word("skills_off_note", language, note=word(skill.note, language))
            if not skill.on and skill.note
            else ""
        )
        lines.append(f"{skill.name}{(' ' + note) if note else ''}")
    return "\n".join(lines)


def mcp_server_text(server: McpServerEntry, language: str | None = None) -> str:
    return word(
        "mcp_server", language, name=server.name, n=len(server.tools), tools=", ".join(server.tools)
    )


def connect_reply(entry: SourceEntry, language: str | None = None) -> str:
    return word(
        "connect_local", language, label=label_of(entry, language), command=entry.fix or "john"
    )
