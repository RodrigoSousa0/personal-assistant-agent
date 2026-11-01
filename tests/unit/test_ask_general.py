"""D4.16: the pure rules behind John AI as a chat.

The typed answer with its three kinds, the conservative checks on a general answer, the words that
mark a question as being about the owner's own data, the claimed-action rule, the abstain text that
says what was searched, and the default agenda window. No model, no database.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from pa.agents import ask
from pa.agents.ask import AskAnswer, EvidenceItem, EvidenceKind, validate_answer
from pa.agents.ask_text import claims_action, fixed, needs_owner_data, nothing_found
from pa.core.results import ErrorCategory, PaError
from pa.memory.agenda import DEFAULT_AGENDA_DAYS, default_agenda_window
from pa.memory.calendar_projection import local_day_start

NOW = "Wed 28 Oct 2026 12:00"


def item(ref: str, kind: EvidenceKind, line: str, when: str = "x") -> EvidenceItem:
    return EvidenceItem(ref, kind, line, when)


def general(text: str, *ids: str) -> AskAnswer:
    return AskAnswer(text=text, evidence_ids=list(ids), kind="general")


# --- the typed answer -----------------------------------------------------------------------------


def test_the_answer_has_text_citations_and_one_of_three_kinds() -> None:
    schema = AskAnswer.model_json_schema()

    assert set(schema["properties"]) == {"text", "evidence_ids", "kind"}
    assert set(schema["required"]) == {"text", "evidence_ids", "kind"}
    assert {"grounded", "general", "abstained"} == set(schema["properties"]["kind"]["enum"])


def test_an_unknown_kind_is_not_an_answer() -> None:
    with pytest.raises(ValidationError):
        AskAnswer.model_validate({"text": "x", "evidence_ids": [], "kind": "confident"})


def test_the_old_two_state_flag_still_reads_as_a_kind() -> None:
    """A reply in the ask-v1 shape is not lost: abstained is abstained, anything else must cite."""
    assert (
        AskAnswer.model_validate({"text": "x", "evidence_ids": [], "abstained": True}).kind
        == "abstained"
    )
    assert (
        AskAnswer.model_validate({"text": "x", "evidence_ids": ["E1"], "abstained": False}).kind
        == "grounded"
    )


def test_the_prompt_version_and_the_role_card_move_together() -> None:
    from pa.agents.roles import ASK

    assert ask.PROMPT_VERSION == ASK.prompt_version == "ask-v2"


# --- validating a general answer ------------------------------------------------------------------


def check(answer: AskAnswer, *, question: str = "whats 1+1?", evidence=(), owner: bool = False):
    supplied = {f"E{n}": e for n, e in enumerate(evidence, 1)}
    return validate_answer(answer, supplied, question=question, now_text=NOW, owner_data=owner)


def test_a_clean_general_answer_that_cites_nothing_is_accepted() -> None:
    assert check(general("1 + 1 is 2.")) is None


def test_a_general_answer_may_not_cite_anything() -> None:
    held = item("event:e1", EvidenceKind.MESSAGE, 'message | text: "hi"')
    assert check(general("1 + 1 is 2.", "E1"), evidence=[held]) is not None


def test_a_grounded_answer_must_still_cite() -> None:
    assert check(AskAnswer(text="1 + 1 is 2.", evidence_ids=[], kind="grounded")) is not None


@pytest.mark.parametrize("text", ["Your meeting is at 14:00.", "See you at 2 pm.", "At 14h30."])
def test_a_general_answer_states_no_time_the_question_and_the_clock_do_not_give(
    text: str,
) -> None:
    assert check(general(text)) is not None


def test_a_time_the_owner_wrote_or_the_clock_shows_may_be_repeated() -> None:
    assert (
        check(general("Yes, 14:00 is in the afternoon."), question="is 14:00 in the afternoon?")
        is None
    )
    # A time is never worked out, even from times the owner gave.
    assert check(general("13:00 in Lisbon."), question="what is 14:00 in Lisbon?") is not None
    assert check(general("It is 12:00 now in Brussels.")) is None


def test_a_date_only_the_evidence_holds_is_refused_but_the_same_date_in_the_question_is_not() -> (
    None
):
    held = item("event:e1", EvidenceKind.MESSAGE, 'message | sent Tue 3 Nov 2026 | text: "lunch"')
    assert check(general("It was on 3 November."), evidence=[held]) is not None
    assert (
        check(
            general("3 November is a Tuesday in 2026."),
            question="what weekday is 3 November 2026?",
            evidence=[held],
        )
        is None
    )
    assert check(general("Christmas is on 25 December."), evidence=[held]) is None


def test_an_amount_that_only_the_evidence_holds_is_refused() -> None:
    held = item("event:e1", EvidenceKind.MESSAGE, 'message | text: "Pay 250 euros to the plumber"')
    assert check(general("That is €250."), evidence=[held]) is not None
    assert check(general("It was 250 euros."), evidence=[held]) is not None
    assert check(general("A plumber charges per hour."), evidence=[held]) is None


def test_a_name_that_only_the_evidence_holds_is_refused() -> None:
    held = item("event:e1", EvidenceKind.MESSAGE, 'message | text: "Ana Pereira owes you lunch"')
    assert check(general("Ana Pereira is a name."), evidence=[held]) is not None
    assert check(general("A name is a label."), evidence=[held]) is None
    assert (
        check(
            general("Ana is short for Anna."),
            question="where does the name Ana come from?",
            evidence=[held],
        )
        is None
    )


def test_a_structural_word_of_an_evidence_line_is_not_a_name() -> None:
    held = item("event:e1", EvidenceKind.CALENDAR, 'calendar | Wed 28 Oct 2026 | title: "x"')
    assert check(general("Calendar apps show a month at a time."), evidence=[held]) is None


def test_a_general_answer_to_a_question_about_the_owners_data_is_refused() -> None:
    assert check(general("Probably Friday."), question="who is my dentist?", owner=True) is not None


def test_a_link_is_refused_in_a_general_answer_too() -> None:
    assert check(general("See evil.example for more.")) is not None


# --- a claimed action -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "I booked it.",
        "Done, I have booked the table.",
        "I've sent the message.",
        "I just moved your meeting.",
        "I scheduled a call with Ana.",
        "I cancelled the dentist.",
        "I paid the invoice.",
        "The flight has been booked.",
        "Já reservei a mesa.",
        "Enviei o email.",
        "Movi a reunião para as 16h.",
        "Marquei a consulta.",
        "O voo foi reservado.",
    ],
)
def test_a_claim_that_something_was_done_is_found(text: str) -> None:
    assert claims_action(text)


@pytest.mark.parametrize(
    "text",
    [
        "I can't book anything from here.",
        "I haven't booked anything.",
        "Booking a flight takes a few minutes.",
        "A booked flight can be changed.",
        "Eu não reservei nada.",
        "1 + 1 is 2.",
        "Your meeting was moved to 16:00 according to the calendar.",
    ],
)
def test_ordinary_sentences_are_not_claims(text: str) -> None:
    assert not claims_action(text)


def test_a_grounded_answer_that_claims_an_action_is_refused_with_the_claim_reason() -> None:
    held = item(
        "event:e1", EvidenceKind.CALENDAR, 'calendar | title: "Review"', "Wed 28 Oct 2026 14:00"
    )
    answer = AskAnswer(text="I moved it.", evidence_ids=["E1"], kind="grounded")
    assert check(answer, evidence=[held]) == ask.CLAIM_REASON


# --- which questions are about the owner's own data -----------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "do I have any meetings?",
        "what's on my calendar?",
        "tenho reuniões?",
        "what time is my dentist appointment?",
        "who is my dentist?",
        "did anyone mention Christmas?",
        "what tasks are due this week?",
        "what did Mum say on WhatsApp?",
        "quais são as minhas tarefas?",
        "alguém mencionou o jantar?",
        "do I have an email from Ana?",
        "what's on tomorrow?",
    ],
)
def test_these_questions_are_about_the_owners_data(question: str) -> None:
    assert needs_owner_data(question)


@pytest.mark.parametrize(
    "question",
    [
        "whats 1+1?",
        "tell me a joke",
        "explain what a VAT number is",
        "conta-me uma piada",
        "explica o que é um número de IVA",
        "what is the capital of France?",
        "what time is it in Tokyo?",
        "what's 15% of my 80 euro bill?",
        "explain how the Gregorian calendar works",
        "how do I write a polite email?",
    ],
)
def test_these_questions_are_not(question: str) -> None:
    assert not needs_owner_data(question)


# --- the abstain text -----------------------------------------------------------------------------


def test_the_abstain_text_says_what_was_searched() -> None:
    assert nothing_found("en", calendar="the next 7 days", default_days=True, messages=True) == (
        "I checked your calendar for the next 7 days and your messages and found nothing "
        "about that."
    )
    assert nothing_found("en", calendar="Fri 30 Oct 2026") == (
        "I checked your calendar for Fri 30 Oct 2026 and found nothing about that."
    )
    assert nothing_found("en", tasks=True, messages=True) == (
        "I checked your open tasks and your messages and found nothing about that."
    )
    assert nothing_found(
        "en", calendar="the next 7 days", default_days=True, tasks=True, messages=True
    ) == (
        "I checked your calendar for the next 7 days, your open tasks and your messages and "
        "found nothing about that."
    )


def test_the_abstain_text_is_in_portuguese_for_a_portuguese_question() -> None:
    assert nothing_found(
        "pt", calendar="Qua 28 Out - Qua 4 Nov 2026", default_days=True, messages=True
    ) == (
        "Verifiquei o teu calendário para os próximos 7 dias e as tuas mensagens e não "
        "encontrei nada sobre isso."
    )
    assert nothing_found("pt", tasks=True) == (
        "Verifiquei as tuas tarefas em aberto e não encontrei nada sobre isso."
    )


def test_when_nothing_was_searched_the_text_still_says_nothing_was_found() -> None:
    assert nothing_found("en") == fixed("abstain", "en")
    assert fixed("abstain", "en") != "I don't see that in your messages or calendar."


# --- the default agenda window --------------------------------------------------------------------


def test_the_default_window_runs_from_now_to_the_end_of_the_seventh_day_after_today() -> None:
    now = datetime(2026, 10, 28, 11, 0, tzinfo=UTC)  # Wednesday 12:00 in Brussels

    start, end = default_agenda_window(now)

    assert DEFAULT_AGENDA_DAYS == 7
    assert start == now
    assert end == local_day_start(date(2026, 11, 5))  # the start of Thursday 5 Nov, Brussels


def test_the_default_window_counts_in_local_days_across_the_clock_change() -> None:
    now = datetime(2026, 10, 24, 10, 0, tzinfo=UTC)  # Saturday, summer time

    _, end = default_agenda_window(now)

    # The end is the start of Sunday 1 Nov in Brussels (winter time, UTC+1) ...
    assert end == datetime(2026, 10, 31, 23, 0, tzinfo=UTC)
    # ... which a plain 8 x 24 h from the same wall-clock moment would miss by an hour.
    assert end - local_day_start(date(2026, 10, 24)) == timedelta(days=8, hours=1)


def test_just_after_midnight_in_brussels_is_still_the_new_local_day() -> None:
    now = datetime(2026, 10, 28, 23, 30, tzinfo=UTC)  # 00:30 Thursday in Brussels

    _, end = default_agenda_window(now)

    assert end == local_day_start(date(2026, 11, 6))


@pytest.mark.parametrize("year", [1, 1969, 2201, 9999])
def test_a_time_outside_the_supported_years_is_a_typed_error_not_an_overflow(year: int) -> None:
    with pytest.raises(PaError) as caught:
        default_agenda_window(datetime(year, 6, 1, 12, 0, tzinfo=UTC))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- every command the owner is told to run is a `john` command ---------------------------------


def test_every_notice_and_fixed_reply_names_only_john_commands() -> None:
    import re

    from pa.agents.ask_sources import SourceKind, SourceReport, SourceState, notice
    from pa.agents.ask_text import _FIXED

    texts = [t for pair in _FIXED.values() for t in pair]
    for kind in SourceKind:
        for state in SourceState:
            for language in ("en", "pt"):
                found = notice(SourceReport(kind, state, "conn_x"), language)
                if found is not None:
                    texts.append(found)
    assert len(texts) > 40
    for text in texts:
        assert "uv run" not in text and not re.search(r"`pa ", text), text
        # a command in backticks is always the `john` program
        for command in re.findall(r"`([^`]+)`", text):
            assert command.startswith("john "), text
