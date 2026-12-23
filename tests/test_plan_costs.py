"""Line items: they add up, survive storage beside the suggestion key, and never leak into it."""

from __future__ import annotations

import pandas as pd

from ais_fmd.domain import plan_costs, spend_kinds

ITEMS = [{"name": "Pizza", "each": 15, "count": 10}, {"name": "Room", "each": 80.5, "count": 1}]


def test_items_win_over_the_rough_figure_only_when_there_are_any():
    assert plan_costs.estimate(ITEMS, 999) == 230.5
    assert plan_costs.estimate([], 120) == 120
    assert plan_costs.estimate([{"name": "", "each": 0, "count": 3}], 120) == 120, "an empty line is not an item"


def test_bad_lines_are_bounded_not_trusted():
    (item,) = plan_costs.clean_items([{"name": "x" * 500, "each": -4, "count": "many"}, "junk", None])
    assert len(item["name"]) == plan_costs.MAX_NAME and item["each"] == 0 and item["count"] == 1


def test_pack_and_unpack_round_trip_with_and_without_a_key():
    for key in ("5|Spring 2027|GBM|1", None):
        back, items = plan_costs.unpack(plan_costs.pack(key, ITEMS))
        assert back == key and plan_costs.total(items) == 230.5
    assert plan_costs.pack("k", []) == "k" and plan_costs.pack(None, []) is None
    assert plan_costs.unpack("k\n#costs={broken") == ("k", [])


def test_club_keys():
    assert plan_costs.club_event_id(plan_costs.club_key(42)) == 42
    assert plan_costs.club_event_id("5|Spring 2027|GBM|1") is None and plan_costs.club_event_id(None) is None


def test_small_kinds_fold_into_one_row_without_losing_money():
    split = pd.DataFrame({"Kind": list("abcdefghij"), "Amount": [100.0 - n for n in range(10)], "Charges": 1, "Share": 0.1})
    folded = spend_kinds.fold_small(split, 7)
    assert len(folded) == 7 and folded.iloc[-1]["Kind"] == "4 smaller kinds"
    assert folded["Amount"].sum() == split["Amount"].sum()
    assert len(spend_kinds.fold_small(split.head(7), 7)) == 7
