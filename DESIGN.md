# Design System — Untitled Fiction Studio

```yaml
name: Untitled Fiction Studio
theme: dual # obsidian (default) | daylight
surfaces:
  obsidian:
    ground: "#000000"
    ink: "#ffffff"
    ink-2: "rgba(255, 255, 255, 0.84)"
    ink-3: "rgba(255, 255, 255, 0.70)"
    ink-4: "rgba(255, 255, 255, 0.58)"
    skel-dim: "rgba(255, 255, 255, 0.48)"
    rule: "rgba(255, 255, 255, 0.14)"
  daylight:
    ground: "#f6f3eb"
    ink: "#141413"
    ink-2: "rgba(20, 20, 19, 0.84)"
    ink-3: "rgba(20, 20, 19, 0.70)"
    ink-4: "rgba(20, 20, 19, 0.58)"
    skel-dim: "rgba(20, 20, 19, 0.44)"
    rule: "rgba(20, 20, 19, 0.15)"
metals:
  obsidian:
    silver: "rgb(192, 192, 192)"
    platinum: "rgb(229, 228, 226)"
    rose-gold: "rgb(183, 110, 121)"
    copper: "rgb(184, 115, 51)"
  daylight:
    silver: "rgb(74, 80, 90)"
    platinum: "rgb(70, 74, 72)"
    rose-gold: "rgb(138, 58, 72)"
    copper: "rgb(138, 74, 24)"
typography:
  family: "Inter, system-ui, -apple-system, sans-serif"
  display: { weight: 300, tracking: "-0.05em" }
  body: { size: "17px", lineHeight: 1.76, weight: 300, tracking: "-0.012em" }
  companion: { size: "14px", lineHeight: 1.68, weight: 300 }
  micro: { size: "11px", tracking: "0.14em", weight: 500, transform: "uppercase" }
  label: { size: "10px", tracking: "0.14em", weight: 500, transform: "uppercase" }
  numbers: "tabular-nums"
layout:
  page-pad: "64px"
  manuscript-max-width: "620px"
  companion-max-width: "480px"
  horizon-height: "1px"
  sky-height: "26vh (min 184px, max 236px)"
  split-columns: "1.08fr 1px 0.92fr"
  radius: "0px–2px (borderless, no cards)"
```

## Purpose & Mood

A **quiet, local, zero-AI provenance writing studio**. Pure surface, hairline rules, restrained emitted metal light, and nothing competing with the prose.

- **Zero AI, zero network chrome:** No API key buttons, no model pickers, no badges, no tooltips, no telemetry dashboards, no scorecards, no onboarding banners.
- **Borderless architecture:** No rounded cards, no modal walls, no drop shadows on writing surfaces, no floating toolbars. Separation comes from negative space, a `1px` breathing horizon rule, and a `1px` vertical spine when a side panel is open.
- **Dual surface:** True `#000000` obsidian dark mode by default; warm archival paper `#f6f3eb` daylight mode via a single bottom-right toggle.
- **Emitted light physics (Obsidian only):** Active links, focus underlines, and the horizon line carry a whisper of `--metal` glow (`text-shadow: 0 0 12px rgba(var(--metal), 0.48)`). On Daylight, metal shifts darker and glow is disabled for crisp ink contrast.

## Core Surfaces (Only Four)

1. **The Desk (`desk`)** — Default centred drafting room.
   - Single-row top bar: piece switcher (`untitled`), `+` new piece, `retitle ✎`, `× piece` on the left; `desk`, `table`, `·`, `notes`, `drawer` on the right.
   - Pure sky band with horizon-seated lowercase display title above a `1px` breathing metallic horizon line.
   - Centred `620px` editable prose column (`17px / 1.76`, `Inter 300`).
   - Minimal bottom manuscript footer: version pills (`v1`, `v2`, …), `+` snapshot, `compare`, `×` delete version, word count, `export ↗` on the left; `drawer`, `notes`, `put on the table →` on the right.
   - Expandable inline export strip under the footer (`standard manuscript (.rtf) ↗`, `markdown (.md) ↗`, `print / pdf ↗`, local backup indicator).
   - Fixed bottom-right ambient corner: accent metal cycle dot (`silver` / `platinum` / `rose-gold` / `copper`) and theme toggle (`☾ dark` / `☀ light`).

2. **Offline Table / Skeleton (`table`)** — Pure-code structural overlay directly over the live editor.
   - Quiet horizontal strip above the prose column: `table · offline`, single `Skeleton` toggle, `close ×`.
   - When active, dims middle sentences in each paragraph (`--skel-dim`) while keeping opening and closing lines at full `--ink`.
   - Plain everyday-fraction caption (e.g. *"Two paragraphs; the first holds most of the piece."*), clickable paragraph proportion bars, and a `4px` whole-piece jump ribbon for longer drafts.
   - Editing on top of a frozen snapshot automatically branches into the next version (`v2`, `v3`…) with a quiet inline status tag (`editing as v2 (v1 kept)`).

3. **Notes & History (`notes`)** — Opens in the right `480px` sticky column across the `1px` vertical spine.
   - Tab switch between `drawer` and `my notes · vN`, plus `close ×`.
   - Borderless focus-underline textarea for the writer's own proofreading notes (carried forward into each new version).
   - Below a hairline divider: plain version-history delta (`prevWords → curWords (±N net)`) and a 1-click `compare vX →` link.

4. **Cut & Seed Drawer (`drawer`)** — Same right `480px` sticky column.
   - List of saved cut lines and sensory seeds with version/paragraph origin metadata (`cut · P2 · v1`), 1-click re-insert at cursor, and delete.
   - Quick borderless input to jot a new seed; `Cmd/Ctrl + Shift + X` lifts selected prose directly into the Drawer.

Plus **Compare View** (in-place inside the `620px` column): sentence-level diff with strikethrough cuts (`--ink-3`), metal-underlined additions (`--ink`), inline `restore ↺` buttons per paragraph/cut, and target version selector.

## Finesse Targets for Stitch

Keep the minimalist gallery aesthetic intact while solving these four concrete polish issues observed on the live `1280×720` Desk view:

1. **Above-the-fold composition & scrollbar:** On an empty draft (or short draft), the manuscript footer currently falls just below the fold and triggers a bright default OS vertical scrollbar against pure `#000000`. Tighten vertical proportions (sky height, top/bottom padding, and editor `min-height`) so the entire empty Desk—top bar, horizon title, writing zone, footer rule/controls, and ambient corner—fits calmly inside a single `1280×720` viewport, with custom hairline scrollbars styled for both Obsidian and Daylight.
2. **Eliminate duplicate navigation chrome:** Currently `table`, `notes`, and `drawer` appear in both the top-right nav *and* the manuscript footer, and the piece title (`untitled`) appears both as an underlined top-bar link and as the huge horizon title. Propose a cleaner division of responsibilities (e.g. piece switching/management in one place, mode switching in one place, version provenance directly under the writing column) with zero redundant labels.
3. **Horizontal axis alignment:** On the empty Desk, the large left-aligned horizon title sits noticeably left of the centered `620px` draft column. Finesse how the horizon title, top bar, and `620px` prose column align so the eye reads one intentional architectural grid on both empty and long drafts (and transitions gracefully when the right companion column opens).
4. **Offline-first typography:** Explore keeping `Inter` bundled/system fallback (`-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`) or pairing an understated literary system serif option for prose—making zero external Google Fonts requests so the studio is genuinely 100% offline.

## Hard Constraints

- **Single-file UI:** Must remain cleanly implementable in `studio_harness/static/index.html` with vanilla HTML, CSS, and JS (no React, no Tailwind build step, no external runtime libraries).
- **Accessibility:** Preserve WCAG AA contrast across both Obsidian (`#000000`) and Daylight (`#f6f3eb`), visible keyboard focus rings (`2px solid rgb(var(--metal))`), and `aria-current` / `aria-pressed` states.
- **No AI affordances:** Never introduce chat boxes, prompt bars, sparkle/magic icons, API key settings, or automated feedback widgets.
- **Print clean:** `@media print` hides all chrome and renders pure black prose on white paper.
