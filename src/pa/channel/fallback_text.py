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
        "stopped": "Stopped, as you asked.",
        "unavailable": "I cannot reach the language model right now. Please try again.",
        "empty": "(no answer)",
        "minimal": "Your reply is ready. Run `john` to read it.",
        "too_long": "That message is too long. Please shorten it.",
        "rate": "That is a lot of questions this hour. Please wait a little.",
        "stale": "I was offline when you asked, so I did not answer. Please ask again.",
        # The hosted model is not taking calls (AD-34, D1.7e): one sentence per reason, none says
        # the turn took too long, none says to try again at once.
        "hosted_budget": (
            "The monthly budget for the Claude API is used up. I will answer again next month, "
            "or after you raise it and restart `john run`."
        ),
        "hosted_cap": "Today's limit of Claude API calls is reached. I will answer again later.",
        "hosted_pause": ("The Claude API asked me to slow down. Please ask again a little later."),
        "hosted_key": (
            "The Claude API key is missing or was refused. Run `john onboard claude` on your "
            "computer, then restart `john run`."
        ),
        "hosted_credit": (
            "The Claude API account has no credit left, or reached its spending limit. Check "
            "both in the Anthropic Console."
        ),
        "hosted_usage": (
            "The usage file of the Claude API cannot be used, so I stopped calling it. Run "
            "`john doctor` on your computer."
        ),
        "hosted_model": (
            "The Claude API does not know the model set in `PA_CLAUDE_MODEL`. Change it on "
            "your computer, then restart `john run`."
        ),
        "hosted_unreachable": (
            "I cannot reach the Claude API right now. Please ask again in a moment."
        ),
    },
    "pt": {
        "unreliable": "Não consegui terminar isso. Tenta outra vez.",
        "budget": "Demorou demasiado, por isso parei. Tenta outra vez.",
        "stopped": "Parei, como pediste.",
        "unavailable": "Não consigo falar com o modelo agora. Tenta outra vez.",
        "empty": "(sem resposta)",
        "minimal": "A tua resposta está pronta. Corre `john` para a ler.",
        "too_long": "Essa mensagem é demasiado longa. Encurta-a, por favor.",
        "rate": "São muitas perguntas esta hora. Espera um pouco.",
        "stale": "Estive offline quando perguntaste, por isso não respondi. Pergunta outra vez.",
        "hosted_budget": (
            "O orçamento mensal da API do Claude esgotou-se. Volto a responder no próximo mês, "
            "ou depois de o aumentares e reiniciares o `john run`."
        ),
        "hosted_cap": (
            "O limite diário de pedidos à API do Claude foi atingido. Volto a responder mais tarde."
        ),
        "hosted_pause": (
            "A API do Claude pediu-me para abrandar. Pergunta outra vez um pouco mais tarde."
        ),
        "hosted_key": (
            "A chave da API do Claude falta ou foi recusada. Corre `john onboard claude` no teu "
            "computador e depois reinicia o `john run`."
        ),
        "hosted_credit": (
            "A conta da API do Claude ficou sem crédito ou chegou ao limite de gastos. Verifica "
            "ambos na Anthropic Console."
        ),
        "hosted_usage": (
            "O ficheiro de utilização da API do Claude não pode ser usado, por isso parei de a "
            "usar. Corre `john doctor` no teu computador."
        ),
        "hosted_model": (
            "A API do Claude não conhece o modelo definido em `PA_CLAUDE_MODEL`. Muda-o no "
            "teu computador e depois reinicia o `john run`."
        ),
        "hosted_unreachable": (
            "Não consigo chegar à API do Claude agora. Pergunta outra vez daqui a pouco."
        ),
    },
}


def fallback(key: str, language: str | None) -> str:
    catalog = FALLBACK.get((language or "en").lower().split("-")[0], FALLBACK["en"])
    return catalog[key]


__all__ = ["FALLBACK", "fallback"]
