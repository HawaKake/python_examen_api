import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.state_machine import (
    TERMINAL,
    TRANSITIONS,
    Event,
    InvalidTransitionError,
    Status,
    next_status,
)


@pytest.mark.parametrize(("status", "event"), list(itertools.product(Status, Event)))
def test_xg_state_machine_exhaustive(status: Status, event: Event) -> None:
    """Les 8 x 7 = 56 couples : autorisé exactement si dans la table, sinon erreur."""
    if (status, event) in TRANSITIONS:
        assert next_status(status, event) == TRANSITIONS[(status, event)]
    else:
        with pytest.raises(InvalidTransitionError):
            next_status(status, event)


def test_terminal_states_have_no_exit() -> None:
    for s in TERMINAL:
        assert not any(k[0] == s for k in TRANSITIONS)


@given(st.lists(st.sampled_from(list(Event)), max_size=30))
def test_xg_random_sequences_stay_in_machine(events: list[Event]) -> None:
    status = Status.CREATED
    for e in events:
        try:
            status = next_status(status, e)
        except InvalidTransitionError:
            continue
        assert status in set(Status)
        assert (status in TERMINAL) or any(k[0] == status for k in TRANSITIONS)
