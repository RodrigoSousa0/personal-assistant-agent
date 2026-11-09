"""The activity lines of a turn (v2 section 2.7, seam b): what John AI looked at, in code's words.

The chat agent reports each tool call as a tool name and a result category (`on_activity`), nothing
else: no argument, no result, no title. This module turns the pair into one catalogued line,
`Calendar   looked at your calendar`, in the owner's language (the transport language, as every
other line code writes beside model text, AD-30 section 6). A tool the catalogue does not know
gets the generic line, never its name, so a program the owner added cannot put text of its own on
the screen. The model never writes these lines and no model text is read to choose one.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ActivityLine", "activity_line"]

DEFAULT_LANGUAGE = "en"

# tool name -> (family, phrase), per language. A family is the short label column.
_CATALOGUE: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "calendar_read": ("Calendar", "looked at your calendar"),
        "calendar_create": ("Calendar", "worked on a new event"),
        "calendar_move": ("Calendar", "worked on moving an event"),
        "calendar_delete": ("Calendar", "worked on removing an event"),
        "flight_search": ("Flights", "looked up flight options"),
        "offers": ("Flights", "looked at the prepared offers"),
        "search": ("Memory", "searched what John AI has read"),
        "memory": ("Notes", "looked at your notes"),
        "task_create": ("Tasks", "worked on a new task"),
        "task_update": ("Tasks", "worked on one of your tasks"),
        "site_add": ("Web sites", "prepared a web site for you to approve"),
        "source_pause": ("Sources", "paused a source"),
        "source_resume": ("Sources", "resumed a source"),
        "web_search": ("Web", "searched the web"),
        "web_read": ("Web", "read a page from a site you trust"),
    },
    "pt": {
        "calendar_read": ("Agenda", "consultou a tua agenda"),
        "calendar_create": ("Agenda", "tratou de um novo evento"),
        "calendar_move": ("Agenda", "tratou de mudar um evento"),
        "calendar_delete": ("Agenda", "tratou de remover um evento"),
        "flight_search": ("Voos", "procurou opções de voo"),
        "offers": ("Voos", "viu as ofertas preparadas"),
        "search": ("Memória", "pesquisou o que o John AI leu"),
        "memory": ("Notas", "consultou as tuas notas"),
        "task_create": ("Tarefas", "tratou de uma nova tarefa"),
        "task_update": ("Tarefas", "tratou de uma das tuas tarefas"),
        "site_add": ("Sites", "preparou um site para aprovares"),
        "source_pause": ("Fontes", "pausou uma fonte"),
        "source_resume": ("Fontes", "retomou uma fonte"),
        "web_search": ("Web", "pesquisou na web"),
        "web_read": ("Web", "leu uma página de um site de confiança"),
    },
}
_GENERIC = {"en": ("Tool", "used a tool"), "pt": ("Ferramenta", "usou uma ferramenta")}
# The ending of a call that did not work, and of one the guard refused to repeat.
_FAILED = {"en": "it did not work", "pt": "não correu bem"}
_BLOCKED = {"en": "not repeated", "pt": "não repetido"}
BLOCKED = "blocked"  # `guarded`'s own category for a tool stopped for the rest of the turn


@dataclass(frozen=True, slots=True)
class ActivityLine:
    family: str
    phrase: str


def _tag(language: str | None) -> str:
    tag = (language or DEFAULT_LANGUAGE).lower().split("-")[0]
    return tag if tag in _CATALOGUE else DEFAULT_LANGUAGE


def activity_line(tool: str, category: str | None, language: str | None = None) -> ActivityLine:
    """The line for one tool call. `tool` and `category` come from the agent's guard and are used
    only as keys: an unknown key gives the generic line, so no other text can reach the screen."""
    tag = _tag(language)
    family, phrase = _CATALOGUE[tag].get(tool, _GENERIC[tag])
    if category is None:
        return ActivityLine(family, phrase)
    ending = _BLOCKED[tag] if category == BLOCKED else _FAILED[tag]
    return ActivityLine(family, f"{phrase}, {ending}")
