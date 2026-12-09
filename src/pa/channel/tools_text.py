"""The words of the Tools area (D11.7a, design 4.2 to 4.6), English and Portuguese.

Both channels draw from the same `ToolsOverview` entries (`pa.ops.tools_catalog`): the terminal
screens ask for `describe(entry, "en")`, Telegram asks in the transport's language, and a test
proves the two say the same thing from the same entry. Only fixed words live here; the only
dynamic parts are counts, ages, provider and skill names, a command from the setup table and a
bot name. No task title, message body, event title, token or MCP description can reach this text,
because the entries never hold one.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime

from pa.ops.setup_steps import DEMO_ACCOUNTS_FIX
from pa.ops.tools_catalog import (
    Mark,
    McpServerEntry,
    McpToolEntry,
    SkillEntry,
    SourceEntry,
    ToolsOverview,
)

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
        "search_off": "off: PA_WEB_SEARCH=off in .env",
        "search_no_key": "not set up (optional): no Tavily key is saved",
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
        "sender_excluded": (
            "Mail from {entry} is not read from now on. {n} stored message(s) were removed."
        ),
        "sender_already": "{entry} was already excluded.",
        "sender_untouched": (
            "{n} Gmail connection(s) are paused or disconnected, so mail already stored from "
            "them was left as it is."
        ),
        "sender_included": (
            "Mail from {entry} is read again from now on. Messages removed earlier stay removed."
        ),
        "sender_not_listed": "{entry} is not on the list.",
        "sender_invalid": "Give an address (name@example.org) or a domain (@example.org).",
        "senders_none": (
            "No sender is excluded. /sources exclude-sender <address or @domain> adds one."
        ),
        "senders_title": "Excluded senders ({n}):",
        "senders_unavailable": "The sender list cannot be used from here.",
        "senders_unreadable": (
            "The excluded-senders file cannot be read, so Gmail is not read until it is fixed: "
            "edit or delete gmail\\excluded-senders.json in the data folder."
        ),
        "mail_filtered": "Bulk mail filtered today: {n} ({reasons}). Excluded senders: {senders}.",
        "mail_filtered_none": "Bulk mail filtered today: 0. Excluded senders: {senders}.",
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
        "disconnect_done": (
            "Disconnected {label}. To connect it again, run {command} on your computer."
        ),
        "disconnect_google": (
            "Google sign-in: on your computer, run john sources disconnect {key} "
            "--remove-google-signin to remove it as well."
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
        "connect_demo": (
            "Demo mode connects no Google account. To connect {label}, {command} on your "
            "computer and restart John AI."
        ),
        "unknown_server": "John AI has no MCP server with that name. /mcp lists them.",
        "locked": "Too many wrong codes. Wait a few minutes, then ask again.",
        "stops_working": "These skills stop working: {names}.",
        "skills_off_note": "off ({note})",
        "no_key": "no Tavily key yet",
        "web_off": "turned off in .env",
        "mcp_server": "{name}: built in, {n} tools that only read: {tools}",
        "mcp_owner": "{name}: added by you, {on} of {n} tools on",
        "mcp_owner_tools_changed": (
            "{name}: added by you, {on} of {n} tools on, {c} changed since you turned them on"
        ),
        "mcp_owner_program_changed": (
            "{name}: added by you, but its program is a different file now, so nothing starts"
        ),
        "mcp_owner_off": "{name}: added by you, off since {date}",
        "mcp_detail_head": (
            "{name}: MCP server added by you, {state}. What it answers is information from "
            "another program; John AI labels it and never treats it as a fact about you."
        ),
        "mcp_state_ready": "ready",
        "mcp_state_changed": "its program changed",
        "mcp_state_off": "off",
        "mcp_t_on": "{tool}: on, used for {label}",
        "mcp_t_off": "{tool}: off",
        "mcp_t_changed": "{tool}: changed, off until you review it",
        "mcp_t_refused": "{tool}: refused, {why}",
        "mcp_t_gone": "{tool}: the program no longer lists it",
        "why_changes_by_name": "its name says {token}; tools from other programs may only read",
        "why_changes_by_hint": "the program says it changes things",
        "why_takes_address": "it takes an address or a recipient ({token})",
        "why_complex_input": "its input is more than plain words and numbers",
        "why_too_large": "its description is too large",
        "why_duplicate_name": "two tools share its name",
        "why_bad_name": "its name is not allowed",
        "mcp_local": (
            "That happens only on your computer, where John AI shows you the program before it "
            "runs it. Run: {command}"
        ),
        "mcp_disable_usage": "Say which tool: /mcp disable <server> <tool>",
        "mcp_off_usage": "Say which server: /mcp off <server>",
        "mcp_tool_off_done": "{tool} from {server} is off. John AI will not use it.",
        "mcp_tool_not_on": "{tool} from {server} was not on. Nothing changed.",
        "mcp_unknown_tool": "{server} has no tool with that name. /mcp {server} lists them.",
        "mcp_builtin_fixed": "{name} is part of John AI and cannot be turned off.",
        "mcp_off_done": (
            "John AI stops using the tools of {server}. Their settings stay; to use them again, "
            "run: john mcp on {server}"
        ),
        "mcp_off_already": "{server} is already off. Nothing changed.",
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
        "search_off": "desligada: PA_WEB_SEARCH=off no .env",
        "search_no_key": "não configurada (opcional): sem chave Tavily guardada",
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
        "sender_excluded": (
            "O correio de {entry} deixa de ser lido. {n} mensagem(ns) guardada(s) removida(s)."
        ),
        "sender_already": "{entry} já estava excluído.",
        "sender_untouched": (
            "{n} ligação(ões) Gmail em pausa ou desligada(s): o correio já guardado delas "
            "ficou como estava."
        ),
        "sender_included": (
            "O correio de {entry} volta a ser lido. As mensagens removidas antes ficam removidas."
        ),
        "sender_not_listed": "{entry} não está na lista.",
        "sender_invalid": "Indica um endereço (nome@exemplo.org) ou um domínio (@exemplo.org).",
        "senders_none": (
            "Nenhum remetente excluído. /sources exclude-sender <endereço ou @domínio> adiciona um."
        ),
        "senders_title": "Remetentes excluídos ({n}):",
        "senders_unavailable": "A lista de remetentes não pode ser usada daqui.",
        "senders_unreadable": (
            "O ficheiro de remetentes excluídos não pode ser lido, por isso o Gmail não é lido "
            "até ser corrigido: edita ou apaga gmail\\excluded-senders.json na pasta de dados."
        ),
        "mail_filtered": (
            "Correio em massa filtrado hoje: {n} ({reasons}). Remetentes excluídos: {senders}."
        ),
        "mail_filtered_none": "Correio em massa filtrado hoje: 0. Remetentes excluídos: {senders}.",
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
        "disconnect_done": (
            "{label} desligado. Para o ligar outra vez, corre {command} no teu computador."
        ),
        "disconnect_google": (
            "Sessão Google: no teu computador, corre john sources disconnect {key} "
            "--remove-google-signin para a remover também."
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
        "connect_demo": (
            "O modo de demonstração não liga nenhuma conta Google. Para ligar {label}, define "
            "PA_MODE=personal no .env do teu computador e reinicia o John AI."
        ),
        "unknown_server": "O John AI não tem nenhum servidor MCP com esse nome. /mcp lista-os.",
        "locked": "Demasiados códigos errados. Espera uns minutos e pede outra vez.",
        "stops_working": "Estas competências deixam de funcionar: {names}.",
        "skills_off_note": "desligada ({note})",
        "no_key": "ainda sem chave Tavily",
        "web_off": "desligada no .env",
        "mcp_server": "{name}: incluído, {n} ferramentas que só leem: {tools}",
        "mcp_owner": "{name}: adicionado por ti, {on} de {n} ferramentas ligadas",
        "mcp_owner_tools_changed": (
            "{name}: adicionado por ti, {on} de {n} ferramentas ligadas, "
            "{c} mudaram desde que as ligaste"
        ),
        "mcp_owner_program_changed": (
            "{name}: adicionado por ti, mas o programa é outro ficheiro agora, "
            "por isso nada arranca"
        ),
        "mcp_owner_off": "{name}: adicionado por ti, desligado desde {date}",
        "mcp_detail_head": (
            "{name}: servidor MCP adicionado por ti, {state}. O que responde é informação de "
            "outro programa; o John AI marca-a e nunca a trata como um facto sobre ti."
        ),
        "mcp_state_ready": "pronto",
        "mcp_state_changed": "o programa mudou",
        "mcp_state_off": "desligado",
        "mcp_t_on": "{tool}: ligada, usada para {label}",
        "mcp_t_off": "{tool}: desligada",
        "mcp_t_changed": "{tool}: mudou, desligada até a reveres",
        "mcp_t_refused": "{tool}: recusada, {why}",
        "mcp_t_gone": "{tool}: o programa já não a lista",
        "why_changes_by_name": (
            "o nome diz {token}; as ferramentas de outros programas só podem ler"
        ),
        "why_changes_by_hint": "o programa diz que altera coisas",
        "why_takes_address": "recebe um endereço ou um destinatário ({token})",
        "why_complex_input": "a entrada é mais do que palavras e números simples",
        "why_too_large": "a descrição é demasiado grande",
        "why_duplicate_name": "duas ferramentas têm o mesmo nome",
        "why_bad_name": "o nome não é permitido",
        "mcp_local": (
            "Isso só se faz no teu computador, onde o John AI te mostra o programa antes de o "
            "correr. Corre: {command}"
        ),
        "mcp_disable_usage": "Diz qual a ferramenta: /mcp disable <servidor> <ferramenta>",
        "mcp_off_usage": "Diz qual o servidor: /mcp off <servidor>",
        "mcp_tool_off_done": "{tool} de {server} está desligada. O John AI não a vai usar.",
        "mcp_tool_not_on": "{tool} de {server} não estava ligada. Nada mudou.",
        "mcp_unknown_tool": (
            "{server} não tem nenhuma ferramenta com esse nome. /mcp {server} lista-as."
        ),
        "mcp_builtin_fixed": "{name} faz parte do John AI e não se pode desligar.",
        "mcp_off_done": (
            "O John AI deixa de usar as ferramentas de {server}. As definições ficam; para as "
            "usar outra vez, corre: john mcp on {server}"
        ),
        "mcp_off_already": "{server} já está desligado. Nada mudou.",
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


def _clean(text: str) -> str:
    """No control or format (bidi, zero-width) character in a line that names something a third
    party or the owner typed: they are dropped."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf"})


def _date(value: datetime | None) -> str:
    return "" if value is None else value.strftime("%Y-%m-%d")


def _owner_line(server: McpServerEntry, language: str | None) -> str:
    """One row of an owner-added server: counts and states only (no program text)."""
    n = len(server.tool_entries)
    if server.state == "changed":
        return word("mcp_owner_program_changed", language, name=server.name)
    if server.state == "off":
        return word("mcp_owner_off", language, name=server.name, date=_date(server.off_since))
    if server.tools_changed:
        return word(
            "mcp_owner_tools_changed",
            language,
            name=server.name,
            on=server.tools_on,
            n=n,
            c=server.tools_changed,
        )
    return word("mcp_owner", language, name=server.name, on=server.tools_on, n=n)


def _mcp_lines(servers: Sequence[McpServerEntry], language: str | None) -> list[str]:
    lines: list[str] = []
    for s in servers:
        if s.builtin:
            lines.append(word("mcp_builtin", language, name=s.name, n=len(s.tools)))
            continue
        line = _owner_line(s, language)
        if s.fix is not None:
            line += ". " + word("on_your_computer", language, command=s.fix)
        lines.append(_clean(line))
    return lines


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


def _why(tool: McpToolEntry, language: str | None) -> str:
    return word(f"why_{tool.refusal}", language, token=tool.refusal_token or "")


def _tool_line(tool: McpToolEntry, language: str | None) -> str:
    match tool.state:
        case "on":
            return word("mcp_t_on", language, tool=tool.name, label=tool.label or "")
        case "changed":
            return word("mcp_t_changed", language, tool=tool.name)
        case "refused":
            return word("mcp_t_refused", language, tool=tool.name, why=_why(tool, language))
        case "gone":
            return word("mcp_t_gone", language, tool=tool.name)
    return word("mcp_t_off", language, tool=tool.name)


def mcp_server_text(server: McpServerEntry, language: str | None = None) -> str:
    if server.builtin:
        return word(
            "mcp_server",
            language,
            name=server.name,
            n=len(server.tools),
            tools=", ".join(server.tools),
        )
    head = word(
        "mcp_detail_head",
        language,
        name=server.name,
        state=word(f"mcp_state_{server.state}", language),
    )
    lines = [head, *(_tool_line(t, language) for t in server.tool_entries)]
    if server.fix is not None:
        lines.append(word("on_your_computer", language, command=server.fix))
    return "\n".join(_clean(line) for line in lines)


# What the chat says for a verb that only works on the owner's computer, per verb.
MCP_LOCAL_COMMANDS = {
    "add": "john mcp add <name> -- <program> [arguments]",
    "enable": "john mcp enable <server> <tool>",
    "on": "john mcp on <server>",
    "review": "john mcp review <server>",
    "try": "john mcp try <server> <tool> [name=value ...]",
    "forget": "john mcp forget <server>",
}


def connect_reply(entry: SourceEntry, language: str | None = None) -> str:
    code = "connect_demo" if entry.fix == DEMO_ACCOUNTS_FIX else "connect_local"
    return word(code, language, label=label_of(entry, language), command=entry.fix or "john")
