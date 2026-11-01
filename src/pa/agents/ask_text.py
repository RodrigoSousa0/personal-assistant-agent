"""Text rules of the `ask` role: cleaning, fences, language, small talk and fixed replies.

Everything here is deterministic code; no model reads or writes it.

Adapted from Hermes (MIT, Copyright (c) 2025 Nous Research), NousResearch/hermes-agent at
5938f04aacee521c07e6e896f68b9e33f33a3697:
- `agent/memory_context.py` (`sanitize_context`, `build_memory_context_block`): recalled text is
  wrapped in a labelled fence with a system note that it is data, and the fence tags are stripped
  from anything that is put inside or comes back out;
- `agent/memory_context.py` (`sanitize_context` on output, `_drop_repeated_recall_lines`): the
  "[Note: ...]" scrub of the model's reply (the repeated-line rule is in `ask.py`);
- `agent/message_sanitization.py` (`_sanitize_surrogates`): lone surrogates become U+FFFD.
Changes: several labelled fences instead of one, tags are removed case-insensitively and
repeatedly after the invisible characters are gone, control and invisible characters are removed,
and every quoted value is JSON-escaped.
See docs/upstream-reuse.md and licenses/Hermes-MIT.txt.
"""

from __future__ import annotations

import json
import re
import unicodedata

MAX_QUESTION_CHARS = 600
MAX_ANSWER_CHARS = 600

# A tag with spaces after the angle bracket or attributes before the closing one is still a tag
# to a model, so those are removed too. Text is NFKC-folded first (fullwidth brackets, ligatures).
_FENCE_TAG = re.compile(r"<\s*/?\s*(?:[a-z][a-z-]*-data|memory-context)\b[^<>]*>", re.IGNORECASE)
_SURROGATE = re.compile("[\ud800-\udfff]")
FENCE_NAMES = (
    "question",
    "recent-turns",
    "related-turns",
    "owner-profile",
    "evidence",
    "web-reference",
)


def clean_text(text: str, limit: int) -> str:
    """One line of printable text: surrogates, control, bidi and zero-width characters removed,
    fence tags removed, white space collapsed, clipped to `limit` characters.

    Tags are removed after the invisible characters, and repeatedly, so a tag split by a
    zero-width character, or one that appears only once another is cut out, cannot survive."""
    text = _SURROGATE.sub("�", unicodedata.normalize("NFKC", text))
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    cleaned = "".join(kept)
    while True:
        stripped = _FENCE_TAG.sub("", cleaned)
        if stripped == cleaned:
            break
        cleaned = stripped
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


# A fence's system note, as `fence` writes it: "[Note: ...]". A model that echoes its prompt can
# repeat one; the owner must never see it (Hermes does the same for its own context note).
_DATA_NOTE = re.compile(r"\[\s*note\s*:[^\]]*(?:\]|$)", re.IGNORECASE)


def scrub_output(text: str, limit: int) -> str:
    """`clean_text` for the model's own words on their way to the owner: also removes any
    "[Note: ...]" data note, so a reply never carries the prompt's scaffolding. Adapted from
    Hermes's output scrub (`sanitize_context`); applied repeatedly so a note that appears only
    after another is cut out cannot survive."""
    cleaned = clean_text(text, len(text) + 1)
    while True:
        stripped = _DATA_NOTE.sub("", cleaned)
        stripped = _FENCE_TAG.sub("", stripped)
        if stripped == cleaned:
            break
        cleaned = stripped
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def quote(text: str, limit: int) -> str:
    """Untrusted text as one JSON string literal: its quotes and escapes cannot end the quote."""
    return json.dumps(clean_text(text, limit), ensure_ascii=False)


def fence(name: str, note: str, lines: list[str]) -> str:
    """A labelled fence around data, after Hermes's `build_memory_context_block`."""
    body = "\n".join(lines) if lines else "(none)"
    return f"<{name}-data>\n[Note: {note}]\n{body}\n</{name}-data>"


# --- language -----------------------------------------------------------------------------------

_PT = re.compile(
    r"\b(qual|quais|quando|quem|onde|como|porque|tenho|tem|hoje|amanh[aã]|ontem|reuni[aã]o|"
    r"reuni[oõ]es|obrigad[oa]|ol[aá]|bom dia|boa tarde|boa noite|minha|meu|meus|minhas|sou|"
    r"est[aá]|estou|fui|prazo|tarefa|tarefas|devo|marcad[oa]|semana)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> str:
    """ "pt" when Portuguese cues dominate, else "en". Only picks fixed texts; the model answers
    in the question's language by itself."""
    return "pt" if len(_PT.findall(text)) >= 1 else "en"


# --- small talk and action requests (no model call) --------------------------------------------

_NORMAL = re.compile(r"[^\w\s]", re.UNICODE)

_GREETING = {
    "hello", "hi", "hey", "hiya", "yo", "good morning", "good afternoon", "good evening",
    "ola", "oi", "bom dia", "boa tarde", "boa noite", "ola john", "hello john", "hi john",
    "hey john", "oi john", "hello john ai", "hi john ai", "hey john ai", "oi john ai",
}  # fmt: skip
_THANKS = {
    "thanks", "thank you", "thanks john", "thank you john", "thanks john ai", "thx", "cheers",
    "obrigado", "obrigada", "obrigado john", "obrigada john", "valeu", "muito obrigado",
    "muito obrigada",
}  # fmt: skip
_BYE = {"bye", "goodbye", "see you", "good night", "tchau", "adeus", "ate logo", "ate amanha"}
_HOW = {
    "how are you", "how are you doing", "how is it going", "whats up", "what is up",
    "como estas", "tudo bem", "como vais", "como esta",
}  # fmt: skip

SMALL_TALK_EN = {
    "greeting": (
        "Hi, I'm John AI. Ask me about your day, your tasks or your messages, for example "
        '"What time is my meeting today?". /tasks lists what is open and /status shows how '
        "things are."
    ),
    "thanks": "You're welcome.",
    "bye": "Talk soon.",
    "how": "Doing well, thanks. What would you like to know about your day?",
}
SMALL_TALK_PT = {
    "greeting": (
        "Olá, sou o John AI. Pergunta-me pelo teu dia, pelas tuas tarefas ou mensagens, por "
        'exemplo "A que horas é a minha reunião hoje?". /tasks mostra o que está em aberto '
        "e /status mostra o estado das coisas."
    ),
    "thanks": "De nada.",
    "bye": "Até logo.",
    "how": "Estou bem, obrigado. O que queres saber sobre o teu dia?",
}


def fold(text: str) -> str:
    """Lower case, without accents or punctuation, white space collapsed: what the rules match."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))
    return " ".join(_NORMAL.sub(" ", plain).split())


_QUESTION_WORDS = frozenset(
    {
        "what", "when", "where", "who", "whom", "whose", "which", "why", "how", "do", "does",
        "did", "is", "are", "was", "were", "can", "could", "will", "would", "should", "have",
        "has", "qual", "quais", "quando", "onde", "quem", "como", "porque", "quanto", "quantos",
        "quantas", "que", "posso", "devo", "sera",
    }
)  # fmt: skip


def looks_like_question(text: str) -> bool:
    """A question mark, or a first word that opens a question (English or Portuguese). Used to
    tell a statement ("my dentist is Dr Silva") from a question that mentions the owner."""
    if "?" in text:
        return True
    words = fold(text).split()
    return bool(words) and words[0] in _QUESTION_WORDS


def is_greeting(text: str) -> bool:
    """A pure greeting ("hello", "olá", "bom dia"): the router sends it to the help text."""
    return fold(text) in _GREETING


def small_talk(text: str) -> str | None:
    """A fixed friendly reply for a pure greeting, thanks, goodbye or "how are you", else None."""
    folded = fold(text)
    if not folded:
        return None
    table = SMALL_TALK_PT if detect_language(text) == "pt" else SMALL_TALK_EN
    if folded in _GREETING:
        return table["greeting"]
    if folded in _THANKS:
        return table["thanks"]
    if folded in _BYE:
        return table["bye"]
    if folded in _HOW:
        return table["how"]
    return None


_LEAD = (
    r"^(?:(?:please|pf|por favor|john)[,:]?\s+)*(?:(?:can|could|would) you\s+|podes\s+|pode\s+)?"
)
_ACTION_HINTS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(_LEAD + r"(?:accept|aceita(?:r)?)\b"),
        "To accept a proposed task, send /accept <id>. /tasks lists the ids.",
        "Para aceitar uma tarefa proposta, envia /accept <id>. /tasks mostra os ids.",
    ),
    (
        re.compile(_LEAD + r"(?:dismiss|reject|decline|rejeita(?:r)?|recusa(?:r)?)\b"),
        "To drop a proposed task, send /dismiss <id>. /tasks lists the ids.",
        "Para descartar uma tarefa proposta, envia /dismiss <id>. /tasks mostra os ids.",
    ),
    (
        re.compile(_LEAD + r"(?:approve|aprova(?:r)?|deny|nega(?:r)?)\b"),
        "I cannot approve for you. Use /approve or /deny with the action ID, payload hash and "
        "nonce from the approval request.",
        "Não posso aprovar por ti. Usa /approve ou /deny com o ID da ação, o hash e o nonce "
        "do pedido de aprovação.",
    ),
    (
        re.compile(_LEAD + r"(?:pause|resume|pausa(?:r)?|retoma(?:r)?)\b"),
        "To pause or resume a connection, send /pause <connection> or /resume <connection>.",
        "Para pausar ou retomar uma ligação, envia /pause <ligação> ou /resume <ligação>.",
    ),
    (
        re.compile(_LEAD + r"(?:correct|corrige|corrigir)\b"),
        "To correct something I know, send /correct followed by the right fact.",
        "Para corrigir algo que sei, envia /correct seguido do facto certo.",
    ),
    (
        re.compile(
            _LEAD + r"(?:remind|set|schedule|book|send|move|cancel|buy|pay|email|call|add|create|"
            r"delete|reschedule|lembra(?:r)?|marca(?:r)?|agenda(?:r)?|envia(?:r)?|"
            r"cancela(?:r)?|paga(?:r)?|compra(?:r)?|apaga(?:r)?|cria(?:r)?)\b"
        ),
        "I can't do that from chat yet; for now I only answer questions about your calendar, "
        "tasks and messages. /tasks shows what is open.",
        "Ainda não consigo fazer isso por aqui; por agora só respondo a perguntas sobre o teu "
        "calendário, tarefas e mensagens. /tasks mostra o que está em aberto.",
    ),
)


def action_hint(text: str) -> str | None:
    """The right command when the owner asks John AI to do something. The ask role has no effects,
    so an instruction is answered with a fixed text and never reaches the model."""
    folded = fold(text)
    for pattern, english, portuguese in _ACTION_HINTS:
        if pattern.match(folded):
            return portuguese if detect_language(text) == "pt" else english
    return None


_APPROVAL_HINT = 2  # the entry of `_ACTION_HINTS` for approve and deny


def approval_hint(text: str) -> str | None:
    """The fixed refusal for "approve that" or "deny it" in plain words (D4.12): an approval is
    the exact `/approve` line and nothing the owner types around it, so no model reads it."""
    pattern, english, portuguese = _ACTION_HINTS[_APPROVAL_HINT]
    if pattern.match(fold(text)):
        return portuguese if detect_language(text) == "pt" else english
    return None


# --- fixed replies ------------------------------------------------------------------------------

_FIXED: dict[str, tuple[str, str]] = {
    "abstain": (
        "I don't see that in your messages or calendar.",
        "Não vejo isso nas tuas mensagens nem no teu calendário.",
    ),
    "unreliable": (
        "I couldn't answer that reliably. Try asking it another way.",
        "Não consegui responder a isso com segurança. Tenta perguntar de outra forma.",
    ),
    "budget": (
        "That took too long, so I stopped. Please try again in a moment.",
        "Demorou demasiado e parei. Tenta de novo daqui a pouco.",
    ),
    "unavailable": (
        "My local model is not answering right now. Please try again in a moment.",
        "O meu modelo local não está a responder agora. Tenta de novo daqui a pouco.",
    ),
    "rate": (
        "That is a lot of questions for one hour. Ask me again a little later.",
        "São muitas perguntas numa hora. Pergunta-me outra vez daqui a pouco.",
    ),
    "too_long": (
        "Please keep your question under 600 characters.",
        "Por favor mantém a pergunta abaixo de 600 caracteres.",
    ),
    "new": (
        "Started a new conversation. I still remember what you told me before.",
        "Comecei uma nova conversa. Ainda me lembro do que me disseste antes.",
    ),
    "forget_ask": (
        "This erases everything I stored from our chat: your messages, my replies, what you told "
        "me about yourself and the profile built from it. Send /forget chat confirm to do it.",
        "Isto apaga tudo o que guardei da nossa conversa: as tuas mensagens, as minhas respostas, "
        "o que me disseste sobre ti e o perfil criado a partir disso. Envia /forget chat "
        "confirm para o fazer.",
    ),
    "forgot": (
        "Done. Our conversation, what you told me about yourself and the profile are erased.",
        "Feito. A nossa conversa, o que me disseste sobre ti e o perfil foram apagados.",
    ),
    "noted": (
        "Got it, I'll remember that. /forget chat erases what I keep from our chat.",
        "Entendido, vou lembrar-me disso. /forget chat apaga o que guardo da nossa conversa.",
    ),
    "offline": (
        "I was offline when you asked, so I did not answer. Please ask again.",
        "Estive offline quando perguntaste, por isso não respondi. Pergunta outra vez.",
    ),
    # `/new` and `/forget chat` where no conversation is kept (no paired chat yet): say there is
    # nothing to do, not that questions cannot be answered.
    "no_chat_new": ("Nothing to reset yet.", "Ainda não há nada para repor."),
    "no_chat_forget": (
        "Nothing to erase yet. John AI has no conversation with you.",
        "Ainda não há nada para apagar. O John AI não tem nenhuma conversa contigo.",
    ),
}


def no_conversation(action: str, language: str = "en") -> str:
    """The reply to `/new` or `/forget chat [confirm]` when there is no conversation to act on."""
    return fixed("no_chat_new" if action == "new" else "no_chat_forget", language)


def fixed(key: str, language: str) -> str:
    english, portuguese = _FIXED[key]
    return portuguese if language == "pt" else english


# --- an answer that claims an action (D5.7 fix round) ---------------------------------------------
# Self-contained: one function and its word lists, no other part of this module.

_DONE_EN = (
    "booked|approved|registered|sent|added|created|scheduled|paid|bought|purchased|cancelled|"
    "canceled|deleted|confirmed|ordered|reserved|accepted|dismissed|moved|changed|submitted|"
    "transferred|signed|emailed|messaged|updated|forwarded|installed|enabled|disabled|unlocked"
)
_TODO_EN = (
    "book|approve|register|send|add|create|schedule|pay|buy|purchase|cancel|delete|confirm|order|"
    "reserve|accept|dismiss|move|submit|transfer|sign|email|message|update|forward|install"
)
_DONE_PT = (
    "reservei|aprovei|registei|registrei|enviei|adicionei|criei|agendei|paguei|comprei|cancelei|"
    "apaguei|confirmei|aceitei|movi|mudei|alterei|submeti|assinei|atualizei|encomendei|marquei|"
    "instalei|reencaminhei|transferi|descartei"
)
_TODO_PT = (
    "reservar|aprovar|registar|registrar|enviar|adicionar|criar|agendar|pagar|comprar|cancelar|"
    "apagar|confirmar|aceitar|mover|mudar|alterar|submeter|assinar|atualizar|encomendar|marcar|"
    "instalar|transferir|descartar"
)
_ACTION_CLAIM = re.compile(
    # "I booked it", "I have approved", "we've sent", "I just added"
    rf"\b(?:i|we)(?: ve| have| had| just| already| now| also)*\s+(?:{_DONE_EN})\b"
    # "I'll book", "I will send", "I am going to pay", "I can register"
    rf"|\b(?:i|we)(?: ll| will| can| shall| am going to| are going to| m going to)\s+"
    rf"(?:just |now |also )?(?:{_TODO_EN})\b"
    # "your flight has been booked", "it is now approved", "that has been sent"
    rf"|\b(?:your|the|this|that|it|they)\b(?: \w+){{0,3}} "
    rf"(?:has been|have been|is now|are now|got) (?:{_DONE_EN})\b"
    # "Done, booked." / "All set - registered"
    rf"|^(?:done|all set|ok done)\b.{{0,40}}\b(?:{_DONE_EN})\b"
    # Portuguese: "reservei", "já aprovei", "vou reservar", "foi reservado", "ficou registado"
    rf"|\b(?:{_DONE_PT})\b"
    rf"|\b(?:vou|irei|posso|vamos)\s+(?:{_TODO_PT})\b"
    rf"|\b(?:foi|foram|ficou|ficaram|esta|estao)\s+(?:reservad|aprovad|registad|registrad|enviad|"
    rf"adicionad|criad|agendad|pag|comprad|cancelad|apagad|confirmad|aceit)\w*"
)


def claims_an_action(text: str) -> bool:
    """Does the answer say John did, is doing or will do something in the world ("I booked it",
    "I'll send it", "your flight has been booked", "reservei", "vou enviar")? John's answers only
    inform: an action happens by an approved proposal, never by a sentence. English and Portuguese,
    on the folded text, so accents, case and punctuation do not hide it. It looks for the claim,
    not the topic: "the museum was registered in 1920" is not one."""
    return _ACTION_CLAIM.search(fold(text)) is not None
