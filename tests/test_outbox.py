"""Background saves: shown at once, written in order, taken back with a reason when they fail."""

from __future__ import annotations

import threading
import time

import pytest

from ais_fmd.data import outbox
from ais_fmd.data.backend import UpdateResult


@pytest.fixture(autouse=True)
def clean():
    outbox.reset()
    yield
    outbox.reset()


def _add(n):
    return {"things": lambda value: value + [n]}


def test_a_save_shows_before_it_is_written_and_stays_shown_after():
    gate = threading.Event()
    read_at = time.time()
    outbox.submit("adding 1", lambda: (gate.wait(5), UpdateResult(updated=1))[1], _add(1))
    assert outbox.apply("things", [], read_at) == [1], "shown while the database is still working"
    gate.set()
    outbox.drain()
    assert outbox.apply("things", [], read_at) == [1], "a copy read before it landed still needs it"
    assert outbox.apply("things", [1], time.time() + 1) == [1], "a copy read afterwards already has it"


@pytest.mark.parametrize("run", [lambda: UpdateResult(error="That term is closed."), lambda: 1 / 0])
def test_a_failed_save_is_taken_back_and_reported_once(run):
    before = outbox.changes()
    outbox.submit("adding 1", run, _add(1))
    outbox.drain()
    assert outbox.apply("things", [], 0.0) == [] and outbox.changes() > before
    (failed,) = outbox.failures(None)
    assert failed.error
    outbox.dismiss(failed.id)
    assert outbox.failures(None) == []


def test_try_again_runs_the_same_save():
    answers = [UpdateResult(error="No network."), UpdateResult(updated=1)]
    outbox.submit("adding 1", lambda: answers.pop(0), _add(1))
    outbox.drain()
    outbox.retry(outbox.failures(None)[0].id)
    outbox.drain()
    assert not outbox.failures(None) and outbox.apply("things", [], 0.0) == [1]


def test_saves_are_written_in_the_order_they_were_made():
    done = []
    for n in range(20):
        outbox.submit(str(n), lambda n=n: (done.append(n), UpdateResult(updated=1))[1], {})
    outbox.drain()
    assert done == list(range(20))
