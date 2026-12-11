---
description: Building or changing any UI (internal tools, product apps, landing pages)
---
<!-- vendored from workspace/.agents/rules/ui.md — do not edit; run `python scripts/sync.py agents` -->

# UI: hierarchy, not density

Owner feedback (2026-11-18): "Too much information, not enough hierarchy. The top level view should be very succinct, then drill-downs give full details." It applies to every UI we build: internal tools, product apps and landing pages.

AI-built pages fail in a predictable way: every field was "relevant" when it was added, so every row shows all of them. Nothing stands out, and the reader has to scan everything. Build the opposite.

## Rules

1. **Each page answers one question first.** Before laying it out, write that question down: "Is anything wrong?", "What needs me?" or "Where is the money?". The answer is the first thing on the page, at a glance.
2. **List rows are short:** icon, name, one status signal, and at most one key number. For example: provider icon · `build-server` · green dot · `6 GB out this month`. Everything else moves to the drill-down.
3. **Details live one click away,** on a detail page, side panel or expandable row. That's where descriptions, specs, IDs, IPs, timestamps, configuration and history go.
4. **Never truncate with "…".** If a value doesn't fit, it doesn't belong at that level. Move it down.
5. **Say each fact once.** Don't put a status in a dot *and* a sentence ("healthy" + "online on the tailnet; running"). The dot is enough. Text only appears when something is wrong, and then it says what's wrong.
6. **Show the normal state quietly and exceptions loudly.** Healthy and OK states are neutral or near-invisible. Colour, weight and position go to what needs attention.
7. **Prefer visuals to words:** icons and logos (venues, chains, providers, assets) with the name on hover, colour coding, small charts and sparklines instead of number dumps.
8. **One primary number per card or row,** big. Secondary numbers are smaller and fewer. If you need a table, the drill-down is probably the place for it.
9. **No descriptions in lists.** A role or description is detail-page content.
10. **Mock-up before building.** A new page or a redesign is first shown to the owner as a mock-up or prototype (an artifact or screenshot), and built only after he reacts. Don't decide layouts through spec text.

## Self-check before you finish a page

1. Can someone tell in 3 seconds whether anything needs attention?
2. Does any row wrap to more than two lines, or carry more than about four elements?
3. Is any text cut off, or repeated in another form?
4. Is every detail still reachable within one click?
