"""
Which semester the pages open on.

The shared rule (`terms.default_semester`) is the latest term with a charge in it. On its own that leaves everyone
on last semester until the first charge of the next one is uploaded, which can be weeks into it. So once that term
is over, the pages move on to the next one the treasurer has set up:

  a VP              as soon as the old term's last day has passed. Most VPs are new each semester, and would
                    otherwise spend the break looking at somebody else's spending (Mason, 2026-12-24).
  everyone else     on the new term's first day (Mason, 2027-01-01). Until then the treasurer is still closing
                    the books on the old one.

Earlier terms stay in every Semester picker. Closing (locking) a term has no part in this: that only makes its
charges read-only.
"""

from __future__ import annotations

import pandas as pd

from ais_fmd.auth import Identity
from ais_fmd.domain import pace
from ais_fmd.domain.terms import date_range_for_semester, default_semester, ordered_semesters


def today() -> pd.Timestamp:
    return pd.Timestamp.today().normalize()


def term_over(terms: pd.DataFrame, semester: str | None) -> bool:
    """The term's last day has passed. Between terms, the semester to work on is the next one."""
    clock = pace.term_clock(terms, semester) if semester else None
    return clock is not None and clock.finished


def opens_on(identity: Identity, bundle) -> str | None:
    """The semester this person's pages open on when the address names none."""
    usual = default_semester(bundle.transactions, bundle.terms)
    if usual is None or not term_over(bundle.terms, usual):
        return usual
    order = ordered_semesters(bundle.terms)
    for name in order[order.index(usual) + 1:]:
        window = date_range_for_semester(bundle.terms, name)
        if window is None or pd.isna(window[0]) or pd.isna(window[1]) or pd.Timestamp(window[1]) < today():
            continue
        begun = pd.Timestamp(window[0]) <= today()
        return name if begun or identity.committee_scoped else usual
    return usual


def is_fresh(identity: Identity, bundle, semester: str | None) -> bool:
    """This is the semester this person's pages have moved on to, and no charge of anybody's is in it yet."""
    return semester is not None and semester == opens_on(identity, bundle) != default_semester(bundle.transactions, bundle.terms)
