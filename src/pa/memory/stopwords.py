"""Portuguese and English stop words for the lexical retrieval lanes (D4.13).

The word lists are data adapted from OpenClaw, `STOP_WORDS_GENERAL` in
`packages/memory-host-sdk/src/host/query-expansion.ts` at commit
`2e5c67e203e66b27d598370fba591a2cc91b201c` (MIT, Copyright (c) 2026 OpenClaw Foundation; the
notice is `licenses/OpenClaw-MIT.txt`). Only the English and Portuguese sections are taken: the
owner writes in those two languages, and a Spanish, Arabic or Korean list would only remove words
that are content in ours. One English word is left out on purpose: "may" is also a month, and a
travel or deadline query needs it.

Why drop them. The lexical lanes match any query word, so a function word ("de", "the", "para")
matches almost every chunk, fills the candidate cap with noise, and takes a query term slot (a
query has eight). Dropping them is a query-side change only: the stored text, the header and the
BM25 statistics of the remaining words are untouched. A query made only of stop words keeps its
words, so it is never turned into an empty one.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence


def fold(word: str) -> str:
    """The comparison form every lexical lane uses: no combining marks, case-folded."""
    stripped = "".join(
        char for char in unicodedata.normalize("NFD", word) if unicodedata.category(char)[0] != "M"
    )
    return stripped.casefold()


_ENGLISH = """
an the this that these those me my we our you your he she it they them is are was were be been
being have has had do does did will would could should can might in on at to for of with by from
about into through during before after above below between under over and or but if then because as
while when where what which who how why yesterday today tomorrow earlier later recently ago just now
thing things stuff something anything everything nothing please help find show get tell give
"""

_PORTUGUESE = """
os as um uma uns umas este esta esse essa eu me meu minha nos nós você vocês ele ela eles elas
de do da em com por para sobre entre ou mas se porque como são foi foram ser estar ter fazer
ontem hoje amanhã antes depois agora recentemente que quê quando onde porquê favor ajuda
"""

# One-letter words (a, e, i, o) are not in the set on purpose: "site a" and "site b" differ by
# exactly that letter, and a letter is no noise worth the risk.
STOP_WORDS: frozenset[str] = frozenset(
    fold(w) for w in (_ENGLISH + _PORTUGUESE).split() if len(fold(w)) > 1
)


def content_words(words: Sequence[str]) -> tuple[str, ...]:
    """`words` without stop words, order kept. When every word is a stop word the words are
    returned unchanged, so a query is never emptied by this filter."""
    kept = tuple(word for word in words if fold(word) not in STOP_WORDS)
    return kept or tuple(words)
