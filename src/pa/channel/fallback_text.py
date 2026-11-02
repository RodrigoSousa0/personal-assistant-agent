"""What code says when the model could not, in the transport's language (AD-30 11.7, D4.17c).

English and Portuguese, keyed by the language the transport reports (Telegram's `language_code`,
the OS locale in the terminal); any other language gets English. The result lines under a reply
(`Added: ...`, `Not done: ...`) take their words from the same two-language catalogue
(`pa.channel.owner_text.LABELS`, D11.8). This module is light on purpose: the
Telegram loop answers a too-long, a stale or a rate-limited question with it without loading the
model libraries.
"""

from __future__ import annotations

# What code says when the model could not. English and Portuguese, keyed by the transport's
# language; any other language gets English (AD-30 11.7).
FALLBACK: dict[str, dict[str, str]] = {
    "en": {
        "unreliable": "I could not finish that. Please try again.",
        "budget": "That took too long, so I stopped. Please try again.",
        "unavailable": "I cannot reach the language model right now. Please try again.",
        "empty": "(no answer)",
        "minimal": "Your reply is ready. Run `john` to read it.",
        "too_long": "That message is too long. Please shorten it.",
        "rate": "That is a lot of questions this hour. Please wait a little.",
        "stale": "I was offline when you asked, so I did not answer. Please ask again.",
    },
    "pt": {
        "unreliable": "Não consegui terminar isso. Tenta outra vez.",
        "budget": "Demorou demasiado, por isso parei. Tenta outra vez.",
        "unavailable": "Não consigo falar com o modelo agora. Tenta outra vez.",
        "empty": "(sem resposta)",
        "minimal": "A tua resposta está pronta. Corre `john` para a ler.",
        "too_long": "Essa mensagem é demasiado longa. Encurta-a, por favor.",
        "rate": "São muitas perguntas esta hora. Espera um pouco.",
        "stale": "Estive offline quando perguntaste, por isso não respondi. Pergunta outra vez.",
    },
}


def fallback(key: str, language: str | None) -> str:
    catalog = FALLBACK.get((language or "en").lower().split("-")[0], FALLBACK["en"])
    return catalog[key]


__all__ = ["FALLBACK", "fallback"]
