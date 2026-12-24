"""
Templates, their filters, and what every page is handed: who is signed in, their
navigation, the hub tabs, and which data this is.
"""

from __future__ import annotations

import hashlib
import re

from datetime import date
from functools import lru_cache
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

import boot  # noqa: F401
import data
import identity as who
import nav
import version
from ais_fmd.config.categories import committee_name

WEB = Path(__file__).parent
APPEARANCES = ("system", "light", "dark")
APPEARANCE_COOKIE = "fmd_appearance"
# Panes are solid on a device that asks for less transparency, unless this browser asked to see the glass anyway.
GLASS_COOKIE = "fmd_glass"


def money(value: float, signed: bool = False) -> str:
    text = f"${abs(value):,.2f}"
    if signed and value:
        return ("+" if value > 0 else "−") + text
    return text


def short_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}"


def long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%A, %B} {d.day}, {d.year}"


def by_month(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """Rows grouped by month, newest first, keeping the order they arrived in."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["month"], []).append(row)
    return list(groups.items())


@lru_cache(maxsize=None)
def _digest(name: str, modified: float, size: int) -> str:
    return hashlib.sha1((WEB / "static" / name).read_bytes()).hexdigest()[:10]  # noqa: S324 - a fingerprint, not a secret


def _static(name: str) -> str:
    """
    A static file's address, stamped with a fingerprint of what is in the file.

    It changes when the file does and only then, so a browser may keep the file for
    good (app.py says so on a stamped address) and still fetches the new one after a
    deploy. A time would not do: every file on the host carries the build's time.
    """
    try:
        about = (WEB / "static" / name).stat()
        stamp = _digest(name, about.st_mtime, about.st_size)
    except OSError:
        stamp = "0"
    return f"/static/{name}?v={stamp}"


FLASH = "flash"
FLASH_KINDS = {"good", "info", "warn", "error"}


def flash(request: Request, kind: str, text: str) -> None:
    """
    Say something on the next page this person sees, once: what a change they just
    made did. It rides in the signed session cookie across the redirect that follows
    a post, so a reload of that page neither repeats the change nor the message.
    """
    request.session[FLASH] = {"kind": kind if kind in FLASH_KINDS else "good", "text": str(text)[:600]}


def is_prefetch(request: Request) -> bool:
    """The browser asking for a page before anyone clicked, because the pointer is on its link (base.html)."""
    return "prefetch" in request.headers.get("Sec-Purpose", "").lower()


def _taken_flash(request: Request) -> dict | None:
    # A part of a page swapped in by HTMX has nowhere to show it; leave it for the next whole page.
    # Nor does a page the browser fetched ahead of a click: it may never be opened.
    if "session" not in request.scope or request.headers.get("HX-Request") == "true" or is_prefetch(request):
        return None
    said = request.session.pop(FLASH, None)
    return said if isinstance(said, dict) and said.get("text") else None


# The pill beside the title: which books this is. The production site shows none, so anything wearing one
# is somewhere it is safe to try things. (label, what it means)
SOURCE_NOTES = {
    "staging": ("STAGING", "Practice site, not the real books"),
    "sample": ("SAMPLE", "Made-up data on this computer"),
}


def _common(request: Request) -> dict:
    """Added to every template. Works with nobody signed in (the sign-in page)."""
    me = getattr(request.state, "identity", None)
    active = getattr(request.state, "page", None)
    active_tab = getattr(request.state, "tab", None)
    appearance = request.cookies.get(APPEARANCE_COOKIE, "system")
    context = {
        "me": me,
        "source": data.SOURCE,
        "source_note": SOURCE_NOTES.get(data.SOURCE),
        "open_mode": who.open_mode(),
        "appearance": appearance if appearance in APPEARANCES else "system",
        "static": _static,
        "active": active,
        "path": request.url.path,
        "flash": _taken_flash(request),
        "glass_clear": request.cookies.get(GLASS_COOKIE) == "clear",
    }
    if me is None:
        return context

    visible = nav.visible(me)

    def links(pages):
        return [
            {"title": p.title, "icon": p.icon, "href": nav.href(me, p), "current": active is not None and p.key == active.key}
            for p in pages
        ]

    tabs = nav.tabs_for(me, active) if active is not None else []
    context.update(
        updates=version.UPDATES[:version.SHOWN],
        me_label=me.role.label,
        me_committee=committee_name(me.committee_id) if me.committee_id is not None else "",
        nav_primary=links(visible.get("", [])),
        nav_profile=links(visible.get(nav.PROFILE, [])),
        # One view needs no switcher, exactly as in the Streamlit hubs.
        tabs=[
            {"label": t.label, "href": t.route, "current": t is active_tab, "built": t.built}
            for t in tabs
        ] if len(tabs) > 1 else [],
    )
    if context["open_mode"]:
        context.update(people=who.sample_people(), person=who.person_label(me))
    else:
        # Offered by who really signed in; the strip on every page says whose view this is.
        context.update(view_people=[label for label, _role, _committee in who.view_people(getattr(request.state, "real", None))],
                       viewing=getattr(request.state, "viewing", None), my_own_view=who.MY_OWN_VIEW)
    return context


_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")


def prose(text: object) -> Markup:
    """
    The findings' own text as HTML. The domain writes it in a little Markdown,
    which the Streamlit pages render: paragraphs, "- " lists, **bold**, `code`,
    and " -- " and "->" set as a dash and an arrow. Everything is escaped first,
    so nothing in the text can become a tag.
    """
    source = str(text or "").replace(" -- ", " — ").replace("->", "→")
    blocks = []
    for block in re.split(r"\n\s*\n", source.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        listed = all(line.startswith("- ") for line in lines)
        inner = [_BOLD.sub(r"<b>\1</b>", _CODE.sub(r"<code>\1</code>", str(escape(line[2:] if listed else line)))) for line in lines]
        blocks.append("<ul>" + "".join(f"<li>{line}</li>" for line in inner) + "</ul>" if listed else "<p>" + " ".join(inner) + "</p>")
    return Markup("".join(blocks))


templates = Jinja2Templates(directory=WEB / "templates", context_processors=[_common])
templates.env.filters["prose"] = prose
templates.env.filters["long_date"] = long_date
templates.env.filters["short_date"] = short_date
templates.env.filters["by_month"] = by_month
templates.env.filters["money"] = money
templates.env.filters["whole"] = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.0f}"
templates.env.filters["dollar"] = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.2f}"


def page(request: Request, template: str, context: dict | None = None, status: int = 200):
    return templates.TemplateResponse(request, template, context or {}, status_code=status)
