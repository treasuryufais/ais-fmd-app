# DESIGN.md

How the new site (`web/`) looks, and the rules that keep later pages looking like it. The Streamlit app
(`app.py`, `ais_fmd/ui`) has its own look and is not covered here.

The whole look is one file, `web/static/fmd.css`. Its tests are `web/tests/test_look.py`.

## Direction

- **Name:** Glass (Spatial Glass, after Apple's).
- **Thesis:** the navigation floats as one capsule the page scrolls under, and cards and tables are panes of
  frosted glass over a pale wash of the two school colours.
- **Refuses:** glass laid over nothing, which is only grey. Every pane has colour or moving content behind it.
- **Mode:** Operate. People come to do a job (check a balance, categorise charges, plan a semester), so
  clarity comes first and the glass stays out of the way of the numbers.
- **Dials:** Variance 1, Density 3, Type contrast 2, Colour restrained (neutrals, one action colour, one
  warning colour), Motion 1.
- **Signature:** the floating capsule of navigation, and a choice of one drawn as a track with the chosen
  item raised on it (a hub's views, the calendar's span, Appearance).
- **Chosen:** 2026-12-22, by Mason, from four directions tried on the real pages (Ledger, Statement,
  Gameday, Glass). He picked Statement first, asked for Glass to compare, and chose Glass.

## Colour

Every colour is a token at the top of `fmd.css`, with a light and a dark value. Components use tokens only.

| Token | Light | Dark | For |
|---|---|---|---|
| `--canvas` | `#F2F3F8` | `#07080D` | The page |
| `--wash-blue`, `--wash-orange` | `#BECCFA`, `#FFCDB6` | `#18235C`, `#4A2413` | The wash behind the page: UF's blue and orange, pale, held still |
| `--card` | `#FFFFFF` | `#1B1E2A` | What a pane is made of (see Glass, below) |
| `--subtle` | `#ECEEF4` | `#262A39` | A solid quiet ground |
| `--ink`, `--ink-soft`, `--ink-mute` | `#0B0D14`, `#363946`, `#4B4F5E` | `#F4F5FA`, `#BEC2D2`, `#969BAE` | Text, in three steps |
| `--action`, `--action-ink`, `--action-tint` | `#0064E0`, `#004CB3`, `#DCEAFF` | `#1F6FEB`, `#8AB4FF`, `#15294D` | The thing to press, the choice made. The focus ring (`--ring`) is `--action-ink`, the step that shows at 3 to 1 on every ground, the wash included |
| `--attention`, `--attention-ink`, `--attention-tint` | `#D6400E`, `#9C2E09`, `#FFE9E0` | `#F0552A`, `#FF9A74`, `#3A2017` | Over budget, an error, something to look at |
| `--positive`, `--warning` (and tints) | `#0B5C31`, `#7C4A03` | `#5CCB86`, `#E8AC4A` | On track; getting close |

**Blue acts and orange warns.** Neither does the other's job. A new control is never orange, and a
warning is never blue.

Charts are the shared Plotly figures (`ais_fmd/ui/charts.py`), with the shared theme's ink, rules and
typeface exchanged for this site's as each is built (`web/charts.py`, `SITE`).

## Glass

- A pane is `--card` at a share, with the page blurred behind it: `--glass` 55% (cards, tables),
  `--glass-thick` 80% (the navigation, buttons, menus, dialogs), `--glass-thin` 30% (an empty day).
- Every blur is `var(--blur)`. Nothing writes `backdrop-filter: blur(...)` directly.
- A pane inside a pane is a `--fill` well with no blur. Glass is never stacked on glass.
- A table's headings and total are nearly solid (92%), so rows scrolling under them leave no ghost.
- Things there are many of (calendar days, a phone's row cards) are translucent but not blurred.
- **Where the device asks for less transparency, or the browser cannot blur, every pane is solid.** Two
  rules at the top of `fmd.css` switch it off. Someone on such a device can still ask for the glass:
  Transparency in the profile menu, shown only there, for that browser only.
- Text contrast is measured on each pane laid over the wash at full strength, and on the bare wash:
  4.5 to 1 or better for every text colour, light and dark.

## Type

- **Family:** the device's own face. `-apple-system, BlinkMacSystemFont, Inter, system-ui, "Segoe UI"`:
  San Francisco on a Mac or iPhone, Segoe on Windows, Inter anywhere else. One family.
- **Scale:** page title 40px/700 with -0.028em tracking (30px on a phone); a figure 34px/600 with
  tabular numerals; body 16px/1.6; table text 13px; captions 14px in `--ink-soft`.
- Hierarchy comes from weight and ink step before size. Money is always tabular.
- Icons: Material Symbols Rounded, one weight, always beside a label or with an `aria-label`.

## Pressing

- Nothing to press is under 24px tall (32px on a phone). Where the mark is smaller, as a calendar day's
  number is, the area that answers reaches past it.
- On a touch screen every field is 16px, because Safari on an iPhone zooms the page in on a smaller
  one and leaves it zoomed. Zooming is never switched off to avoid this.
- Every control shows the one ring, `2px solid var(--ring)`, on keyboard focus. A row that holds a link
  shows the ring around the whole row.

## Space, shape, depth

- **Space:** a 4px base. Cards pad 22px by 24px (16px on a phone); a list card pads 16px by 20px.
- **Shape:** round. Capsules (999px) for the navigation, buttons, pills and tracks; 26px for a pane
  (22px on a phone); 20px for a table; 16px for a well inside a pane; 12px for a field; 14px for a
  calendar day.
- **Depth:** one strategy. A pane has a 1px inner rim, a 1px highlight along its top, and a soft
  two-layer drop (`--pane`). There are no other shadows.

## Motion

- A button scales to 0.97 while pressed (120ms), only where the device has not asked for less motion.
- Nothing animates on scroll or on load.
- Going from one page to the next, the old page gives way to the new one in 130ms, linear, with the bar holding
  still (a cross-document view transition). Nothing is named to move by itself: a glass pane lifted out of the
  page loses the blur behind it while it moves. Off where the device has asked for less motion.

## Components

- **Navigation:** one floating capsule, sticky. The page you are on is a filled well in action blue ink.
  Tabs that do not fit go under a More menu at the end of the bar (the page you are on always stays in the
  bar). Without scripts they scroll inside it, and the edge they run past fades, so a tab is never cut off hard.
  On a phone a tab is its word alone and the profile is its icon, which shows three or four tabs and not two.
  It stays at the top: Safari on an iPhone floats its own bar at the bottom.
- **A choice of one** (`.subtabs`, `.segs`, `.segmented`): a grey track with the chosen item raised in
  white. Use it for views of one thing, never for actions.
- **How settled a planned event is** reads from its outline and fill, and is said in words in its label: dashed outline for
  an idea, tinted for on the calendar, solid action blue for finalized. On Events a sent event that isn't final is dashed
  and says "Not final yet".
- **Editing an event** happens in a drawer on the right (`dialog.planeditor`), so the calendar stays in view. On a phone it
  fills the screen.
- **Buttons:** one primary per region, solid `--action` with white text. Every other button is thick
  glass. Destructive actions ask first.
- **Tables:** real `<table>`s in a pane, hairline row rules, no column rules, 40px rows. On a phone each
  row becomes its own small pane with labelled values.
- **Fields:** a `--fill` well, 12px corners, label above.
- **Notices:** tinted by meaning (`--attention-tint`, `--warning-tint`, `--positive-tint`), always with words.

## Voice

Plain and exact, in the treasurer's words. Sentence case. Figures before adjectives.

## Do / Don't

- Do reach for a token. Don't write a hex colour in a rule.
- Do use `--action` for anything pressable or chosen. Don't use orange to decorate.
- Do give every pane something behind it. Don't put glass on a flat ground or on other glass.
- Do route every blur through `var(--blur)`. Don't blur many small things at once.
- Do check a new text colour over the wash (`test_look.py` does it for the tokens). Don't put small
  `--ink-mute` text on a tint.
- Do keep tables as tables. Don't turn rows into cards on a desktop.
- Do build the phone layout with the page. Don't let a page scroll sideways.

## History

- 2026-12-22: Glass. System face, action blue `#0064E0`, attention orange `#D6400E`. Before it, the new
  site carried the Streamlit app's look (Onest, warm grey, orange accent) while pages were ported.
