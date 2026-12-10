# Design direction — Portfolio Manager app (redesign)

Phone-first private app for one KTrade account (PSX, Shariah-compliant). Not a marketing
site: the cinematic-site-builder standards are applied to an app (design tokens, motion
language, one signature moment, AI-tell avoidance, screenshot QA). No SEO/copy/launch phases.

## Mood in one sentence
A private banker's terminal in your pocket: calm and dark, one big honest number, and every
figure tells you where it came from and how fresh it is.

## References (what we take from each)
- **KTrade app** (your daily driver; screenshots you shared): dark theme, net-worth hero with
  an All time / Today switch and a sparkline, holding cards with Curr / Avg / Inv, value and
  P&L, sector tag under the symbol, eye icon to hide amounts. Keep this familiarity, so switching
  between the two apps feels natural.
- **Robinhood-style home**: one huge number, the chart under it, and the whole screen's accent
  following today's direction (green day / red day).
- **Revolut / Wealthsimple**: calm surfaces separated by tone, not outlines; segmented
  controls; bottom sheets for detail instead of new pages.
- **Reel library → "UI scenes that assemble into a bento grid"**: the Home overview is a bento
  of cards (allocation, movers, automations, agent insight) that assembles on first open.
- **Reel library → AI-design tells to avoid**: applied as hard rules (below).
- Not researched live: Mobbin needs a login, and new sites need your approval on the computer.

## Palette (dark only; contrast checked against the background)
| Role | Hex | Use |
|---|---|---|
| bg | `#0A0D10` | page |
| surface | `#11161B` | cards (tone change, **no outline**) |
| surface-2 | `#182027` | raised: sheets, inputs, pressed |
| hairline | `#222B34` | single dividers inside lists only |
| text | `#E9EEF3` | primary (15.8:1) |
| muted | `#8996A4` | labels (6.1:1) |
| gain | `#22C983` | up / success (8.3:1) |
| loss | `#FF6B6B` | down / failure (6.6:1) |
| warn | `#F2B544` | delayed / stale / partial (10:1) |
| accent | `#8FA8FF` | links, focus, selected tab (8.1:1) |

The hero gets a soft radial glow in gain or loss tone at 8% opacity on green or red days.
That's the only decorative colour.

## Typography
- System stack (`system-ui`: Roboto on your Android, SF on iPhone): zero download, instant,
  offline. **Tabular numerals everywhere money appears** (`font-variant-numeric: tabular-nums`).
- Scale: hero number 40/44 bold (-1px tracking); section titles 17 semibold; body 15;
  labels 12.5 medium muted; numbers in lists 15 semibold.
- Optional upgrade: self-host Inter (free, OFL). Needs your OK to download the font files.

## Layout system
- 4-pt spacing: 4 / 8 / 12 / 16 / 24 / 32. Screen padding 16. Card radius 16, inner 12.
- Cards are surface-tone blocks with no border, no side stripe, and never nested in grey wrappers.
- Bottom tab bar (5 tabs) with safe-area padding; the selected tab gets an accent icon and a
  label. On a wide screen it becomes a left rail with a 2-column body.
- Bottom sheets (drag handle, swipe down to close) for holding detail, add trade and run logs.

## Information architecture (new)
1. **Home**: net worth hero (count-up, Today / All time switch, change chip, sparkline once
   history exists), price-freshness line, eye toggle to hide amounts. Bento: allocation by
   sector (stacked bar), today's top movers (2 up, 2 down), automations status (last run of
   each, green or red), latest agent insight with an "Ask" button, quick action "Add trade".
2. **Holdings**: KTrade-style cards: symbol + company name + sector; Curr / Avg / Inv; value,
   P&L Rs and %, today's change; status chip. Sort (value, P&L %, today, A–Z) via a segmented
   control. A price tick flashes the number green or red. Tap a card to open the holding sheet:
   position stats, why the price has its status, this stock's ledger entries, its alert rules,
   and "Ask the agent about SYS".
3. **Agent**: chat with suggested-prompt chips ("How did I do today?", "What should I trim?",
   "Explain SYS's drop") and context-aware answers. Typing indicator.
4. **Activity** (was Systems): every automation's runs as a feed with clear ✓ / ✗, duration,
   summary and log in a sheet. "Run now" shows live progress and a toast when it finishes.
   This is the "did my system actually run?" feedback you asked for.
5. **More**: ledger, add trade, opening balance, reconcile, alert rules, notifications,
   watchlist, log out.

## New functionality
- **Add trade sheet** (Buy / Sell / Dividend / Deposit / Withdrawal / Fee) from Home and
  Holdings: symbol autocomplete from holdings and watchlist; shows the resulting
  shares and average cost before saving.
- **Sector and company name** for each symbol from TradingView's free scanner (cached daily).
- **Net-worth history**: a daily snapshot saved by the end-of-day job, starting today, which
  powers the sparkline and an All-time chart as days accumulate (honest "history starts
  10 Dec" label until then).
- **Hide amounts** (eye) remembered on the device, for using the app in public.
- Skeleton loading, pull to refresh, haptic tick on actions (`navigator.vibrate`) where supported.

## Motion language
- Easing `cubic-bezier(.2,.8,.2,1)`; durations 160 ms (taps), 240 ms (sheets, tabs),
  600 ms (number count-up, price flash). Web Animations API: no library and no build step.
- What moves: hero number count-up (on open and on refresh), bento cards rise 8 px and fade in
  with a 40 ms stagger (first open only), price flash on change, sheets sliding up, toasts.
- What never moves: lists while you read, layout on refresh (no jumps), anything with
  `prefers-reduced-motion` (instant swaps).

## Signature moment
**The morning glance.** Open the app and the net-worth number counts up from the value you
last saw to now. Today's change chip appears beside it, the sparkline draws left to right and
the hero glows faintly green or red. The bento then settles in beneath. In about 2 seconds,
without reading a word, you know how your day went.

## Hard rules (AI-design tells to avoid; checked in QA)
- No outline on every rounded box and no coloured stripe down a card's side: separate with tone,
  space or one hairline.
- No italic serif for emphasis: emphasise with weight, size, colour or position.
- No cards inside grey boxes; no panel repeating its own title.
- One label per field, with no placeholder echoing it and no kicker over every heading.
- Check against real data on a real phone, not just "looks finished".

## Assets needed
None: icons are inline SVG drawn by us, fonts are the system stack, data is already in the
app. Optional: Inter font files (free, needs a download OK).
