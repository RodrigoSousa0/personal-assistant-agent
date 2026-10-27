"""Retrieval evaluation on synthetic labelled queries (dev only; AD-26 item 8, D4.9).

What it measures. Given labelled queries (a question and the document keys that answer it) and a
retrieval function, it reports recall@k, precision@k and MRR over the ranked document keys, per
corpus and per query kind, for one retrieval profile. `run_synthetic_evaluation` runs the two
profiles, `lexical` and `hybrid`, over one synthetic corpus indexed in a throwaway store, and
`write_ragas_jsonl` writes the per-query results as JSON lines for Ragas' ID-based context metrics
(`retrieved_context_ids` against `reference_context_ids`; the plain `question` field repeats
`user_input`).

What it does not claim. With the offline `FakeEmbedder` the dense lane "knows" only the concept
table in this module, which stands in for what a real embedding model knows. A result with it
shows that the computation, the fusion and the pinning work; it says nothing about how good
`nomic-embed-text` is. That number comes from `tests/local/test_dense_local.py`, run by the
orchestrator with the real model.

Data. Every document and query is synthetic: topics a household might have (a trip, a dentist, a
bill), in Portuguese and English. Each topic has a relevant message, a same-topic message on an
earlier day (so a date can tell them apart), a distractor that shares one surface word with the
query, and five query kinds: paraphrase (no word in common with the text), Portuguese/English mix,
exact ID, temporal (a date plus a topic word) and distractor (a misleading surface word). The
observation corpus holds typed offers with source refs.

Runtime code must never import this package; it is evaluation only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path

import numpy as np

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.chunk_index import ChunkIndex, ChunkQuery, TextItem
from pa.memory.chunks import Corpus
from pa.memory.dense import DenseIndex, Embedder, FakeEmbedder, unit_rows
from pa.memory.retrieval import CANDIDATE_LIMIT
from pa.ops.config import RetrievalProfile

EVAL_NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
EVAL_OWNER = OwnerId("eval_owner")
EVAL_CONNECTION = ConnectionId("eval_chat")
_PRINCIPAL = "eval_principal"
_BASE_DAY = date(2026, 10, 12)
DEFAULT_K = 5
# Said wherever a number from the offline fake embedder could be mistaken for a measurement.
COMPUTATION_ONLY_NOTE = "fake embedder: computation only, not a quality claim"


class QueryKind(StrEnum):
    PARAPHRASE = "paraphrase"
    MIXED_LANGUAGE = "mixed_language"
    EXACT_ID = "exact_id"
    TEMPORAL = "temporal"
    DISTRACTOR = "distractor"


@dataclass(frozen=True, slots=True)
class SyntheticDoc:
    key: str
    corpus: Corpus
    text: str
    day: date
    source_ref: str  # the provider ID (personal) or the source ref (observation)


@dataclass(frozen=True, slots=True)
class LabelledQuery:
    query_id: str
    corpus: Corpus
    kind: QueryKind
    question: str
    relevant: tuple[str, ...]  # document keys
    # What the trusted caller passes as exact IDs. A query's own words never pin anything except an
    # issued event or obligation ID, so an exact-ID query carries its ID here, as a request would.
    exact_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Topic:
    slug: str
    keyword: str  # in both the relevant message and its twin; the temporal query's topic word
    doc: str
    twin: str
    distractor: str
    paraphrase: str
    mixed: str
    misleading: str  # a surface word of the distractor plus words that mean the target
    concepts: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _Offer:
    slug: str
    text: str
    paraphrase: str
    mixed: str
    concepts: Mapping[str, tuple[str, ...]]


_TOPICS: tuple[_Topic, ...] = (
    _Topic(
        "trip",
        "Natal",
        "Tenho de reservar o voo para dezembro, Natal em família.",
        "Já pesquisei voos para o Natal, ainda sem preços.",
        "O voo da pomba foi lindo no parque.",
        "book a flight for christmas",
        "reservar flight natal",
        "pomba book flight christmas",
        {
            "flight": ("voo", "voos", "flight", "flights", "plane"),
            "book": ("reservar", "book"),
            "holiday": ("natal", "christmas", "dezembro", "december"),
        },
    ),
    _Topic(
        "dentist",
        "dentista",
        "Marcar consulta no dentista na terça às 15h.",
        "O dentista remarcou para a semana seguinte.",
        "A terça foi dia de chuva no parque.",
        "schedule teeth checkup appointment",
        "marcar checkup dentista",
        "chuva schedule teeth checkup",
        {
            "dentist": ("dentista", "dentist", "teeth", "tooth"),
            "appointment": ("consulta", "appointment", "checkup", "marcar", "schedule"),
        },
    ),
    _Topic(
        "rent",
        "renda",
        "Pagar a renda do apartamento até dia 5.",
        "A renda subiu dez euros este mês.",
        "O apartamento do vizinho tem vista para o mar.",
        "settle monthly housing payment",
        "pagar rent apartamento",
        "vizinho settle housing payment",
        {"pay": ("pagar", "pay", "settle", "payment"), "housing": ("renda", "rent", "housing")},
    ),
    _Topic(
        "birthday",
        "aniversário",
        "Comprar presente para o aniversário da mãe sábado.",
        "A mãe quer um bolo de chocolate no aniversário.",
        "O presente do concurso chegou atrasado.",
        "get a gift for mom's birthday party",
        "buy presente mãe birthday",
        "concurso gift mom birthday",
        {
            "gift": ("presente", "gift", "present"),
            "birthday": ("aniversário", "birthday"),
            "mother": ("mãe", "mom", "mother"),
            "buy": ("comprar", "buy", "get"),
        },
    ),
    _Topic(
        "car",
        "revisão",
        "Levar o carro à revisão na oficina na quinta.",
        "A oficina ligou: a revisão custa duzentos euros.",
        "O carro de brincar está na caixa.",
        "vehicle service at the garage thursday",
        "revisão car garage quinta",
        "brincar vehicle service garage",
        {
            "car": ("carro", "car", "vehicle"),
            "service": ("revisão", "service", "maintenance"),
            "garage": ("oficina", "garage", "workshop"),
            "thursday": ("quinta", "thursday"),
        },
    ),
    _Topic(
        "invoice",
        "fatura",
        "Enviar a fatura do cliente até sexta.",
        "A fatura do cliente foi corrigida.",
        "O cliente do restaurante pediu a conta.",
        "send the bill to the customer by friday",
        "enviar invoice cliente",
        "restaurante send bill customer",
        {
            "invoice": ("fatura", "invoice", "bill"),
            "send": ("enviar", "send", "dispatch"),
            "customer": ("cliente", "customer", "client"),
            "friday": ("sexta", "friday"),
        },
    ),
    _Topic(
        "passport",
        "passaporte",
        "Renovar o passaporte no consulado antes de março.",
        "O consulado pede duas fotografias para o passaporte.",
        "O consulado do clube reúne em março.",
        "renew travel document before march",
        "renovar passport março",
        "clube renew travel document",
        {
            "passport": ("passaporte", "passport", "document"),
            "renew": ("renovar", "renew"),
            "march": ("março", "march"),
        },
    ),
    _Topic(
        "gym",
        "ginásio",
        "Cancelar a inscrição do ginásio este mês.",
        "O ginásio cobrou a mensalidade outra vez.",
        "A inscrição no concurso termina hoje.",
        "end my fitness club membership",
        "cancelar gym inscrição",
        "concurso end fitness membership",
        {
            "gym": ("ginásio", "gym", "fitness"),
            "cancel": ("cancelar", "cancel", "end"),
            "membership": ("inscrição", "membership"),
        },
    ),
    _Topic(
        "groceries",
        "supermercado",
        "Comprar leite e ovos no supermercado hoje à noite.",
        "O supermercado fecha às nove.",
        "O leite derramou-se na mesa.",
        "pick up milk eggs at the store tonight",
        "buy leite eggs supermercado",
        "derramou pick milk eggs store",
        {
            "milk": ("leite", "milk"),
            "eggs": ("ovos", "eggs"),
            "store": ("supermercado", "store", "supermarket"),
            "buy": ("comprar", "buy", "pick"),
        },
    ),
    _Topic(
        "meeting",
        "reunião",
        "Preparar a apresentação da reunião de segunda.",
        "A reunião de segunda mudou para as dez.",
        "A apresentação do livro é no sábado.",
        "get the slides ready for monday team call",
        "preparar slides reunião",
        "livro slides ready team call",
        {
            "slides": ("apresentação", "slides", "presentation"),
            "meeting": ("reunião", "meeting", "call"),
            "prepare": ("preparar", "prepare", "ready"),
            "monday": ("segunda", "monday"),
        },
    ),
    _Topic(
        "prescription",
        "farmácia",
        "Levantar a receita médica na farmácia amanhã.",
        "A farmácia fecha ao domingo.",
        "A receita do bolo leva três ovos.",
        "fetch the prescription from the pharmacy tomorrow",
        "levantar prescription farmácia",
        "bolo fetch prescription pharmacy",
        {
            "prescription": ("receita", "prescription"),
            "pharmacy": ("farmácia", "pharmacy", "chemist"),
            "fetch": ("levantar", "fetch", "collect"),
            "tomorrow": ("amanhã", "tomorrow"),
        },
    ),
    _Topic(
        "taxes",
        "impostos",
        "Entregar a declaração de impostos até junho.",
        "O prazo dos impostos foi prorrogado.",
        "A declaração de amor foi no jardim.",
        "file my tax return before summer",
        "entregar tax declaração",
        "amor file tax return",
        {
            "tax": ("impostos", "tax", "taxes"),
            "file": ("entregar", "file"),
            "return": ("declaração", "return", "filing"),
            "summer": ("junho", "summer", "june"),
        },
    ),
)

_OFFERS: tuple[_Offer, ...] = (
    _Offer(
        "flight_lisbon",
        "Voo Bruxelas Lisboa 23 dezembro 06:45 142 EUR bagagem de porão incluída",
        "plane ticket lisbon capital",
        "voo para lisbon",
        {"flight": ("voo", "plane", "flight"), "lisbon": ("lisboa", "lisbon", "capital")},
    ),
    _Offer(
        "flight_porto",
        "Voo Bruxelas Porto 24 dezembro 09:10 168 EUR sem bagagem",
        "cheap plane ticket oporto",
        "flight para porto",
        {"flight": ("voo", "plane", "flight"), "porto": ("porto", "oporto")},
    ),
    _Offer(
        "hotel_lisbon",
        "Hotel centro de Lisboa duas noites 220 EUR pequeno-almoço incluído",
        "accommodation downtown capital two nights",
        "hotel in lisboa",
        {
            "hotel": ("hotel", "accommodation", "lodging"),
            "lisbon": ("lisboa", "lisbon", "capital"),
            "nights": ("noites", "nights"),
        },
    ),
    _Offer(
        "train_paris",
        "Comboio Bruxelas Paris sexta 17:30 59 EUR primeira classe",
        "rail ticket french capital friday",
        "train para paris",
        {
            "train": ("comboio", "train", "rail"),
            "paris": ("paris", "french"),
            "friday": ("sexta", "friday"),
        },
    ),
    _Offer(
        "car_rental",
        "Aluguer de carro em Faro três dias 95 EUR seguro incluído",
        "vehicle hire algarve three days",
        "rental de carro em faro",
        {
            "rental": ("aluguer", "hire", "rental"),
            "car": ("carro", "car", "vehicle"),
            "faro": ("faro", "algarve"),
            "days": ("dias", "days"),
        },
    ),
    _Offer(
        "concert",
        "Bilhete concerto Lisboa sábado 21:00 45 EUR fila dez",
        "show ticket saturday evening",
        "ticket para o concert",
        {
            "concert": ("concerto", "concert", "show", "gig"),
            "ticket": ("bilhete", "ticket"),
            "saturday": ("sábado", "saturday"),
        },
    ),
    _Offer(
        "restaurant",
        "Mesa para quatro no restaurante às 20:00 sexta confirmada",
        "dinner reservation for four friday night",
        "mesa para four sexta",
        {
            "restaurant": ("restaurante", "dinner", "restaurant"),
            "table": ("mesa", "reservation", "table"),
            "four": ("quatro", "four"),
            "friday": ("sexta", "friday"),
        },
    ),
    _Offer(
        "bill_due",
        "Prazo da fatura de eletricidade termina dia 30 valor 74 EUR",
        "power bill deadline thirtieth",
        "fatura power deadline",
        {
            "electricity": ("eletricidade", "power", "electric"),
            "invoice": ("fatura", "bill", "invoice"),
            "deadline": ("prazo", "deadline"),
        },
    ),
)


def _concept_table() -> dict[str, str]:
    table: dict[str, str] = {}
    for concepts in (*(t.concepts for t in _TOPICS), *(o.concepts for o in _OFFERS)):
        for concept, words in concepts.items():
            for word in words:
                table[word] = concept
    return table


# The words the offline embedder treats as meaning the same thing: a stand-in for a real model.
SYNTHETIC_CONCEPTS: Mapping[str, str] = _concept_table()


def synthetic_documents() -> tuple[SyntheticDoc, ...]:
    docs: list[SyntheticDoc] = []
    for index, topic in enumerate(_TOPICS):
        day = _BASE_DAY + timedelta(days=index)
        docs.append(
            SyntheticDoc(f"p_{topic.slug}", Corpus.PERSONAL, topic.doc, day, f"msg_{3000 + index}")
        )
        docs.append(
            SyntheticDoc(
                f"p_{topic.slug}_twin",
                Corpus.PERSONAL,
                topic.twin,
                day - timedelta(days=10),
                f"msg_{3100 + index}",
            )
        )
        docs.append(
            SyntheticDoc(
                f"p_{topic.slug}_distractor",
                Corpus.PERSONAL,
                topic.distractor,
                day - timedelta(days=3),
                f"msg_{3200 + index}",
            )
        )
    for index, offer in enumerate(_OFFERS):
        docs.append(
            SyntheticDoc(
                f"o_{offer.slug}",
                Corpus.OBSERVATION,
                offer.text,
                _BASE_DAY,
                f"offer_{9101 + index}",
            )
        )
    return tuple(docs)


def synthetic_queries() -> tuple[LabelledQuery, ...]:
    by_key = {doc.key: doc for doc in synthetic_documents()}
    queries: list[LabelledQuery] = []
    for topic in _TOPICS:
        target = by_key[f"p_{topic.slug}"]

        def add(
            kind: QueryKind, question: str, target: SyntheticDoc = target, slug: str = topic.slug
        ) -> None:
            queries.append(
                LabelledQuery(
                    f"q_{slug}_{kind.value}",
                    Corpus.PERSONAL,
                    kind,
                    question,
                    (target.key,),
                    (target.source_ref,) if kind is QueryKind.EXACT_ID else (),
                )
            )

        add(QueryKind.PARAPHRASE, topic.paraphrase)
        add(QueryKind.MIXED_LANGUAGE, topic.mixed)
        add(QueryKind.EXACT_ID, f"ver {target.source_ref}")
        add(QueryKind.TEMPORAL, f"{target.day.isoformat()} {topic.keyword}")
        add(QueryKind.DISTRACTOR, topic.misleading)
    for offer in _OFFERS:
        target = by_key[f"o_{offer.slug}"]
        for kind, question in (
            (QueryKind.PARAPHRASE, offer.paraphrase),
            (QueryKind.MIXED_LANGUAGE, offer.mixed),
            (QueryKind.EXACT_ID, f"ver {target.source_ref}"),
        ):
            queries.append(
                LabelledQuery(
                    f"q_{offer.slug}_{kind.value}",
                    Corpus.OBSERVATION,
                    kind,
                    question,
                    (target.key,),
                    (target.source_ref,) if kind is QueryKind.EXACT_ID else (),
                )
            )
    return tuple(queries)


# --- metrics -------------------------------------------------------------------------------------


def recall_at_k(ranked: Sequence[str], relevant: Collection[str], k: int) -> float:
    """Share of the relevant keys among the first k ranked keys (0 when nothing is relevant)."""
    return len(set(ranked[:k]) & set(relevant)) / len(relevant) if relevant else 0.0


def precision_at_k(ranked: Sequence[str], relevant: Collection[str], k: int) -> float:
    """Relevant keys among the first k, over k: a short ranking is not rewarded for being short."""
    return len(set(ranked[:k]) & set(relevant)) / k


def reciprocal_rank(ranked: Sequence[str], relevant: Collection[str]) -> float:
    for position, key in enumerate(ranked, 1):
        if key in relevant:
            return 1 / position
    return 0.0


@dataclass(frozen=True, slots=True)
class Metrics:
    queries: int
    recall: float
    precision: float
    mrr: float


@dataclass(frozen=True, slots=True)
class QueryResult:
    query: LabelledQuery
    ranked: tuple[str, ...]  # document keys, best first, each once


def score(results: Sequence[QueryResult], k: int) -> Metrics:
    if not results:
        return Metrics(0, 0.0, 0.0, 0.0)
    n = len(results)
    return Metrics(
        n,
        sum(recall_at_k(r.ranked, r.query.relevant, k) for r in results) / n,
        sum(precision_at_k(r.ranked, r.query.relevant, k) for r in results) / n,
        sum(reciprocal_rank(r.ranked, r.query.relevant) for r in results) / n,
    )


@dataclass(frozen=True, slots=True)
class ProfileReport:
    profile: RetrievalProfile
    k: int
    overall: Metrics
    by_corpus: Mapping[Corpus, Metrics]
    by_kind: Mapping[QueryKind, Metrics]
    results: tuple[QueryResult, ...]
    embedder: str = ""
    computation_only: bool = False

    def subset(self, kind: QueryKind) -> Metrics:
        return self.by_kind[kind]

    def summary(self) -> str:
        def line(label: str, m: Metrics) -> str:
            return (
                f"  {label:<16} n={m.queries:<3} recall@{self.k}={m.recall:.3f} "
                f"precision@{self.k}={m.precision:.3f} mrr={m.mrr:.3f}"
            )

        rows = [f"{self.profile.value}", line("overall", self.overall)]
        if self.computation_only:
            rows.insert(1, f"  {COMPUTATION_ONLY_NOTE}")
        rows += [line(corpus.value, m) for corpus, m in self.by_corpus.items()]
        rows += [line(kind.value, m) for kind, m in self.by_kind.items()]
        return "\n".join(rows)


def evaluate_profile(
    profile: RetrievalProfile,
    queries: Sequence[LabelledQuery],
    search: Callable[[LabelledQuery], Sequence[str]],
    *,
    k: int = DEFAULT_K,
    embedder: str = "",
    computation_only: bool = False,
) -> ProfileReport:
    """Run `search` for every query and score the ranked document keys. A query the profile
    refuses (`invalid_input`) counts as an empty ranking, which is what the owner would get."""
    results: list[QueryResult] = []
    for query in queries:
        try:
            ranked = tuple(dict.fromkeys(search(query)))
        except PaError as exc:
            if exc.category is not ErrorCategory.INVALID_INPUT:
                raise
            ranked = ()
        results.append(QueryResult(query, ranked))
    return ProfileReport(
        profile=profile,
        k=k,
        embedder=embedder,
        computation_only=computation_only,
        overall=score(results, k),
        by_corpus={
            corpus: score([r for r in results if r.query.corpus is corpus], k)
            for corpus in Corpus
            if any(r.query.corpus is corpus for r in results)
        },
        by_kind={
            kind: score([r for r in results if r.query.kind is kind], k)
            for kind in QueryKind
            if any(r.query.kind is kind for r in results)
        },
        results=tuple(results),
    )


# --- the Ragas export --------------------------------------------------------------------------


def write_ragas_jsonl(path: Path, reports: Sequence[ProfileReport]) -> int:
    """One JSON object per (profile, query), UTF-8, one per line. Returns the line count.

    `user_input`, `retrieved_context_ids` and `reference_context_ids` are Ragas' names for an
    ID-based retrieval sample; `question` repeats `user_input`. Only IDs and the synthetic
    question are written, never document text."""
    lines = 0
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for report in reports:
            for result in report.results:
                handle.write(
                    json.dumps(
                        {
                            "profile": report.profile.value,
                            "embedder": report.embedder,
                            "note": COMPUTATION_ONLY_NOTE if report.computation_only else "",
                            "query_id": result.query.query_id,
                            "corpus": result.query.corpus.value,
                            "kind": result.query.kind.value,
                            "question": result.query.question,
                            "user_input": result.query.question,
                            "retrieved_context_ids": list(result.ranked[: report.k]),
                            "reference_context_ids": list(result.query.relevant),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )
                lines += 1
    return lines


# --- the synthetic index and the two profiles ---------------------------------------------------


def eval_context() -> TrustedContext:
    return issue_trusted_context(EVAL_OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@dataclass(frozen=True, slots=True)
class SyntheticIndex:
    index: ChunkIndex
    ctx: TrustedContext
    doc_of: Mapping[str, str]  # event ID (personal) or source ref (observation) -> document key


def build_synthetic_index(store: Store, dense: DenseIndex | None) -> SyntheticIndex:
    """Write the synthetic corpus into an empty store and index it (and embed it, when `dense`
    is given and its embedder is up)."""
    ctx = eval_context()
    index = ChunkIndex(store, dense)
    store.connections.register_connection(
        ctx,
        Connection(
            connection_id=EVAL_CONNECTION,
            owner_id=EVAL_OWNER,
            provider="whatsapp",
            provider_principal=_PRINCIPAL,
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        EVAL_NOW - timedelta(days=60),
    )
    doc_of: dict[str, str] = {}
    personal: list[EventId] = []
    observations: list[TextItem] = []
    for position, doc in enumerate(synthetic_documents()):
        at = datetime(doc.day.year, doc.day.month, doc.day.day, 9, position % 50, tzinfo=UTC)
        if doc.corpus is Corpus.PERSONAL:
            event_id = EventId(f"eval_event_{position:03d}")
            store.events.record_source_event(
                ctx,
                SourceEvent(
                    event_id=event_id,
                    owner_id=EVAL_OWNER,
                    connection_id=EVAL_CONNECTION,
                    connection_generation=1,
                    provider_id=doc.source_ref,
                    revision="1",
                    revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                    event_kind=EventKind.MESSAGE,
                    provider_principal=_PRINCIPAL,
                    resource_id="eval_thread",
                    author_handle="eval_contact",
                    anchor=TemporalAnchor(
                        precision=TemporalPrecision.INSTANT,
                        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                        at=at,
                        zone="Europe/Brussels",
                    ),
                    observed_at=at,
                    content_hash=content_hash(doc.text),
                ),
                doc.text,
            )
            personal.append(event_id)
            doc_of[event_id] = doc.key
        else:
            observations.append(
                TextItem(source_kind="offer", source_ref=doc.source_ref, text=doc.text, at=at)
            )
            doc_of[doc.source_ref] = doc.key
    index.index_personal(ctx, personal)
    index.index_texts(ctx, Corpus.OBSERVATION, observations)
    return SyntheticIndex(index, ctx, doc_of)


def _chunk_query(query: LabelledQuery) -> ChunkQuery:
    return ChunkQuery(
        corpora=(query.corpus,),
        query=query.question,
        cutoff=EVAL_NOW,
        now=EVAL_NOW,
        limit=CANDIDATE_LIMIT,
    )


def lexical_search(synthetic: SyntheticIndex) -> Callable[[LabelledQuery], list[str]]:
    def search(query: LabelledQuery) -> list[str]:
        found = synthetic.index.search(synthetic.ctx, _chunk_query(query))
        return [synthetic.doc_of[h.event_id or h.source_ref] for h in found.hits]

    return search


def hybrid_search(synthetic: SyntheticIndex) -> Callable[[LabelledQuery], list[str]]:
    def search(query: LabelledQuery) -> list[str]:
        found = synthetic.index.hybrid_search(
            synthetic.ctx, _chunk_query(query), exact_ids=query.exact_ids
        )
        return [synthetic.doc_of[h.event_id or h.source_ref] for h in found.hits]

    return search


@dataclass(frozen=True, slots=True)
class EvaluationRun:
    lexical: ProfileReport
    hybrid: ProfileReport

    @property
    def reports(self) -> tuple[ProfileReport, ProfileReport]:
        return (self.lexical, self.hybrid)


def run_synthetic_evaluation(
    store: Store, embedder: Embedder, *, k: int = DEFAULT_K, min_cosine: float | None = None
) -> EvaluationRun:
    """Index the synthetic corpus in `store` (which must be empty and is only for this), embed it
    with `embedder`, and score the lexical and hybrid profiles on every labelled query."""
    synthetic = build_synthetic_index(store, DenseIndex(store, embedder, min_cosine=min_cosine))
    queries = synthetic_queries()
    try:
        name = embedder.identity().model
    except PaError:
        name = "unavailable"  # the profiles still run: hybrid degrades to lexical
    computation_only = isinstance(embedder, FakeEmbedder)
    return EvaluationRun(
        lexical=evaluate_profile(
            RetrievalProfile.LEXICAL,
            queries,
            lexical_search(synthetic),
            k=k,
            embedder=name,
            computation_only=computation_only,
        ),
        hybrid=evaluate_profile(
            RetrievalProfile.HYBRID,
            queries,
            hybrid_search(synthetic),
            k=k,
            embedder=name,
            computation_only=computation_only,
        ),
    )


def cosine_calibration(embedder: Embedder) -> dict[str, float]:
    """Cosine of every query to its relevant documents and to the other documents of its corpus,
    summarised, to choose `PA_DENSE_MIN_COSINE` from. A floor between `irrelevant_p95` and
    `relevant_p10` drops most off-topic chunks and keeps about nine in ten answers. The numbers
    describe this synthetic set and this embedder only (documents are embedded as bare text,
    without the contextual header the index adds), so they are a starting point, not a verdict."""
    docs = synthetic_documents()
    dimension = embedder.identity().dimension
    matrix = unit_rows(embedder.embed_documents([d.text for d in docs]), dimension, len(docs))
    relevant: list[float] = []
    irrelevant: list[float] = []
    for query in synthetic_queries():
        vector = unit_rows(embedder.embed_query(query.question), dimension, 1)[0]
        for doc, score in zip(docs, matrix @ vector, strict=True):
            if doc.corpus is not query.corpus:
                continue
            (relevant if doc.key in query.relevant else irrelevant).append(float(score))
    return {
        "relevant_min": float(np.min(relevant)),
        "relevant_p10": float(np.percentile(relevant, 10)),
        "relevant_median": float(np.median(relevant)),
        "irrelevant_median": float(np.median(irrelevant)),
        "irrelevant_p95": float(np.percentile(irrelevant, 95)),
        "irrelevant_max": float(np.max(irrelevant)),
    }
