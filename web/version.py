"""
What changed in the site, newest first: the note at the bottom of every signed-in page.

Add an entry with each pull request that changes something a person can see, numbered with that pull request,
and written for the officers who use the site. The hosted site has neither `docs/` nor the Git history, so the
list is kept here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

REPO = "https://github.com/treasuryufais/ais-fmd-app"
SHOWN = 4           # how many updates the note lists


@dataclass(frozen=True)
class Update:
    pr: int
    on: date
    title: str
    changes: tuple[str, ...]

    @property
    def href(self) -> str:
        return f"{REPO}/pull/{self.pr}"

    @property
    def day(self) -> str:
        return f"{self.on:%B} {self.on.day}, {self.on.year}"


UPDATES = (
    Update(119, date(2027, 1, 1), "Every page opens on the new semester", (
        "From a semester's first day, pages open on it for everyone, even before its first bank statement is uploaded.",
        "Until then, an empty page says why. Earlier semesters are still in the Semester box.",
        "Home keeps asking for the new semester's budgets until they are set.",
    )),
    Update(117, date(2027, 1, 1), "The roster counts only people", (
        "Notes under a membership sheet, such as a total, are no longer counted as members who haven't paid.",
        "Reading a new sheet says which rows it left out.",
        "On Home, the last amount on the spend pace chart is no longer cut off.",
    )),
    Update(115, date(2027, 1, 1), "Every page checked for layout and matching numbers", (
        "The plan's spreadsheet says what its calendar says: where an event came from, what the budget doesn't pay for, events with no cost yet, and the same totals.",
        "Home counts who paid dues against the roster, as the Dues page does.",
        "On a phone, charts fit their names and amounts, and small buttons are easier to press.",
        "The Events calendar starts its weeks on Sunday and shows times as 7:00 PM, as Plan does.",
        "Help names each page as it is called now.",
    )),
    Update(114, date(2027, 1, 1), "Projected costs on the Events tab", (
        "Events shows what each committee put down as an event's cost: on the calendar, in the list, and when you open the event.",
        "Projected costs, under the calendar, lists every planned event with its projected cost beside what was spent, even if it isn't on the club calendar yet.",
        "A VP sees their own committee's. The treasurer and president see everyone's.",
    )),
    Update(113, date(2027, 1, 1), "One plan page, as a calendar or a spreadsheet", (
        "My Plan is one page now. The switch right above the events shows them as a calendar or a spreadsheet, and nothing else on the page changes.",
        "The budget, the buttons and the charts are the same in both, and the semester you picked stays picked.",
        "The treasurer can type in the spreadsheet too, for any committee.",
    )),
    Update(111, date(2026, 12, 31), "Suggestions in one list", (
        "On the plan, press Suggestions to search past events by name, with when each was last held and what it cost.",
        "Pick one and it opens filled in. Change what you like, then add it.",
        "No charges linked means nobody has matched a charge to it yet, not that it was free.",
        "The calendar now uses the full width, and explanations moved behind the ? buttons.",
    )),
    Update(110, date(2026, 12, 31), "An event's charges, easier to read", (
        "Open an event to see each charge with the day it was bought and, if different, the day the bank posted it.",
        "The treasurer answers Yes or No for each one. Charges that don't fit are listed apart, with the reason.",
        "A bar tab is no longer suggested for an event that was over in the daytime, such as a morning tailgate.",
    )),
    Update(109, date(2026, 12, 31), "Gators games and a spreadsheet copy", (
        "The plan's calendar shows football, men's basketball and baseball games. Switch each one on or off.",
        "Game times come from floridagators.com and update as they are announced.",
        "Events and My Plan have a Download button that saves every event as a spreadsheet.",
    )),
    Update(108, date(2026, 12, 31), "See where the term will end", (
        "The spending pace charts on Home and My Committee add your planned events, as a dashed blue line.",
        "The line moves when an event is added or its cost changes in the plan.",
    )),
    Update(107, date(2026, 12, 31), "Pair charges faster", (
        "The treasurer can match charges to events one at a time, with number keys.",
        "An event that was already over when something was bought is no longer offered as its match.",
    )),
    Update(106, date(2026, 12, 31), "Count who came", (
        "Events has a new Attendance page. On the day of your event, tap + as people walk in, or type the number after.",
        "It lists your past events that still need a number, so you can fill them in together.",
        "My Committee has a button to it on the day of an event.",
    )),
    Update(104, date(2026, 12, 26), "Two people, one plan", (
        "My Plan: two VPs can work on the plan at the same time. Changes to different events are all kept.",
        "If someone changed the same thing after you opened it, the page tells you who and what before it saves over it.",
    )),
    Update(102, date(2026, 12, 26), "What pays for itself", (
        "Formal and merch: only what tickets or sales don't cover counts against the budget. Money left over is added to it "
        "for other events, and the page says so.",
        "Passport has its own budget, apart from Membership's.",
        "My Plan is the one place a VP plans, as a planner or a spreadsheet. Matching charges to events is the treasurer's job.",
    )),
    Update(101, date(2026, 12, 24), "A fresh start each semester", (
        "Once a semester ends, a VP's pages open on the next one: no charges yet, and the events to plan first. "
        "Earlier semesters are still in the Semester box.",
        "Events: the calendar opens on the next month with an event, not the last one.",
    )),
    Update(99, date(2026, 12, 23), "Planned until the statement is in", (
        "My Plan and Events > Plan: an event that has passed still counts as planned, marked \"Waiting for transaction log\", "
        "until the treasurer uploads statements after it. That happens at the start of each week.",
        "My Committee: the reimbursements section is gone.",
    )),
    Update(98, date(2026, 12, 23), "Simpler pages for VPs", (
        "My Committee: one budget card, explanations behind a ?, and past terms as a table.",
        "My Plan: your plan is now your events, on a calendar or as a spreadsheet you can type in.",
        "Events: the calendar sources fold away, and matching purchases to events is the treasurer's job.",
        "Charges: the treasurer can link a month of charges from a table.",
        "Every page: this note, so you can see what changed.",
    )),
    Update(96, date(2026, 12, 23), "Before a budget is set", (
        "Until the treasurer sets a semester's budget, pages show what the same semester had last year, and say so.",)),
    Update(83, date(2026, 12, 23), "Between semesters", (
        "Over a break, My Plan opens on next semester and My Committee says what comes next.",)),
)
