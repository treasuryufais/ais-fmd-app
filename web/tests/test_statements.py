"""When a planned event stops counting as planned: the first statement upload on a later day than the event."""

from __future__ import annotations

from datetime import date

import pytest

import statements

from .conftest import uploaded

TODAY = date(2027, 2, 10)       # a Wednesday; statements go in on Mondays


@pytest.mark.parametrize(("when", "opens"), [
    ([], date.min),                                                             # nothing uploaded: nothing is caught up with
    ([None], date.min),
    (["2027-02-08 14:00:00"], date(2027, 2, 8)),                                # as SQLite stamps it
    (["2027-02-08T14:00:00.123456+00:00"], date(2027, 2, 8)),                   # as Postgres does
    (["2027-02-01 14:00:00", "2027-02-08T14:00:00+00:00", None], date(2027, 2, 8)),
    (["2027-02-08 02:00:00"], date(2027, 2, 7)),                                # nine on Sunday evening on campus
    (["2027-02-11 02:00:00"], TODAY),
    (["2027-03-01 14:00:00"], TODAY),                                           # never past today
])
def test_the_uploads_reach_up_to_the_day_of_the_latest_one(monkeypatch, when, opens):
    uploaded(monkeypatch, *when)
    assert statements.open_from(TODAY) == opens


@pytest.mark.parametrize(("day", "waits"), [
    (date(2027, 2, 5), False),      # Friday, before Monday's upload
    (date(2027, 2, 8), True),       # the day of the upload: that evening's charges are not in it
    (date(2027, 2, 9), True),
    (TODAY, False), (date(2027, 2, 12), False), (None, False),
])
def test_a_past_event_waits_until_an_upload_on_a_later_day(day, waits):
    assert statements.waiting(day, TODAY, date(2027, 2, 8)) is waits
