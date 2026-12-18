# Palette and colour roles

One colour, one meaning. Every colour in `app.css` comes from a token below, named by role (not by hue). Raw hex appears only in the two token blocks (light in `:root`, dark in `@media (prefers-color-scheme: dark)`); a test checks this. Dark follows the OS setting (Material Ocean surfaces with colourful accents; no powerline chevrons); light uses the same roles with darker values. No script is involved.

Contrast is the WCAG ratio and colour distance is CIELAB dE76, both computed by `scripts/palette_check.py` (stdlib only, no network) from the values in `app.css`. Run `python scripts/palette_check.py` for the full report and `--markdown` for the token table below. Body text needs 4.5:1; large text and UI parts need 3:1. Fills (twin and subject colours used as an edge, bar or segment, not as text) are UI parts and need 3:1; the ones used as text also meet 4.5:1 except `--twin-b` on a raised surface (use `--twin-b-text` for text). The card outline is a visibility aid for containers (about 2.1 to 2.6 against the page), not a required UI boundary, because every card also carries a coloured edge and a raised header bar.

## Tokens

| Token | Dark | Light | Meaning | Where used | Contrast, dark | Contrast, light |
|---|---|---|---|---|---|---|
| `--color-bg` | `#0f111a` | `#f2f3f9` | Page background | body | 16.6 (text on it) | 15.3 (text on it) |
| `--color-surface` | `#1a1c25` | `#ffffff` | Card surface | cards, panels, tiles, sidebar, tab bar, chips, status strip | 15.0 (text on it) | 17.0 (text on it) |
| `--color-raised` | `#232635` | `#eaecf5` | Raised surface | card header bars, hover, twin header panel | 13.2 (text on it) | 14.4 (text on it) |
| `--color-border` | `#2f3347` | `#ccd0e0` | Hairline border | dividers inside cards (decorative) | 1.4 on surface (decorative) | 1.5 on surface (decorative) |
| `--color-outline` | `#4f5675` | `#9aa0bb` | Card outline | outline of every card, tile and strip, so a card is visible on the page | 2.6 on page | 2.3 on page |
| `--color-border-strong` | `#6d7396` | `#7b819e` | UI boundary (3:1 or more) | tag and chip outlines, hollow row markers | 3.7 surface / 3.2 raised | 3.8 surface / 3.3 raised |
| `--color-text` | `#eef0fb` | `#1a1c25` | Body text | all body text, headings | 15.0 surface / 13.2 raised | 17.0 surface / 14.4 raised |
| `--color-muted` | `#a6abc4` | `#4a4f68` | Secondary text | captions, previews, labels, axis text | 7.5 surface / 6.6 raised | 8.0 surface / 6.8 raised |
| `--color-on-fill` | `#0f111a` | `#ffffff` | Text on a filled accent | current nav item, primary button | see below | see below |
| `--color-primary` | `#7cc4ff` | `#0b4f8a` | Primary actions and links | links (always underlined), buttons, focus ring | 9.1 surface / 8.0 raised | 8.4 surface / 7.1 raised |
| `--color-alert` | `#f07623` | `#a8470a` | Needs attention / follow-up | banner edge, follow-up items and tile count, flagged lab tag | 5.9 surface / 5.2 raised | 5.9 surface / 5.0 raised |
| `--color-alert-bg` | `#2b2019` | `#fdeee2` | Tint behind attention items | banner, follow-up items | see below | see below |
| `--color-critical` | `#ff6b62` | `#b3261e` | Critical or error only | failed-update strip | 6.1 surface / 5.4 raised | 6.5 surface / 5.5 raised |
| `--color-critical-bg` | `#35191d` | `#fdebea` | Tint behind critical | reserved | see below | see below |
| `--twin-a` | `#c386f1` | `#7a3db0` | Twin A identity (fill, edge) | nav item, tile and card edge, header edge | 6.5 surface / 5.7 raised | 6.7 surface / 5.7 raised |
| `--twin-a-text` | `#c386f1` | `#7a3db0` | Twin A identity as text | tile and card title, nav label | 6.5 surface / 5.7 raised | 6.7 surface / 5.7 raised |
| `--twin-b` | `#2e9599` | `#17696d` | Twin B identity (fill, edge) | nav item, tile and card edge, header edge | 4.8 surface / 4.2 raised | 6.4 surface / 5.4 raised |
| `--twin-b-text` | `#4cc3c8` | `#17696d` | Twin B identity as text | tile and card title, nav label | 8.0 surface / 7.1 raised | 6.4 surface / 5.4 raised |
| `--subject-summary` | `#f4f4f6` | `#1a1c25` | Subject: Summary (ink) | summary card edge, chip, heading dot | 15.5 surface / 13.7 raised | 17.0 surface / 14.4 raised |
| `--subject-followups` | `#f07623` | `#a8470a` | Subject: Follow-ups (same hue as alert) | follow-ups edge, chip, tile marker | 5.9 surface / 5.2 raised | 5.9 surface / 5.0 raised |
| `--subject-growth` | `#9be564` | `#2a7430` | Subject: Growth | growth edge, charts, weight marker | 11.1 surface / 9.8 raised | 5.8 surface / 4.9 raised |
| `--subject-brady` | `#ff479c` | `#c4165f` | Subject: Bradycardia | brady edge, event strip, marker | 5.4 surface / 4.7 raised | 5.8 surface / 4.9 raised |
| `--subject-feeds` | `#ffe9aa` | `#5b3d0a` | Subject: Feeds | feeds edge, intake strip, marker | 14.1 surface / 12.5 raised | 9.9 surface / 8.4 raised |
| `--subject-labs` | `#89ddff` | `#0a6b8a` | Subject: Labs | labs edge, lab sparklines, marker | 11.2 surface / 9.9 raised | 6.0 surface / 5.1 raised |
| `--subject-notes` | `#b3a99a` | `#7a6652` | Subject: Notes (taupe) | notes edge, chip only | 7.3 surface / 6.5 raised | 5.5 surface / 4.6 raised |
| `--nav-home` | `#c9cde4` | `#3d4260` | Overview item accent | Overview nav item | 10.8 surface / 9.5 raised | 9.8 surface / 8.3 raised |
| `--focus-on-fill` | `#0f111a` | `#ffffff` | Focus ring on a filled nav item | ring inside the current nav item | 7.2 on twin-a / 5.3 on twin-b / 12.0 on nav-home | 6.7 on twin-a / 6.4 on twin-b / 9.8 on nav-home |

## Text on a filled accent (`--color-on-fill`)

| Fill | Dark | Light |
|---|---|---|
| `--color-primary` | 10.0 | 8.4 |
| `--twin-a` | 7.2 | 6.7 |
| `--twin-b` | 5.3 | 6.4 |
| `--nav-home` | 12.0 | 9.8 |
| `--subject-growth` | 12.4 | 5.8 |
| `--subject-brady` | 5.9 | 5.8 |
| `--subject-feeds` | 15.7 | 9.9 |
| `--subject-labs` | 12.4 | 6.0 |
| `--subject-notes` | 8.1 | 5.5 |
| `--subject-summary` | 17.1 | 17.0 |
| `--color-alert` | 6.6 | 5.9 |
| `--color-critical` | 6.8 | 6.5 |

## Round 2 changes

- **Summary** is now ink (near white in dark, near black in light), no longer lilac next to Twin A purple (dE 68 dark, 70 light). Notes moved from slate to taupe so Summary and Notes differ (dE 28 dark, 40 light).
- **Non-subject rows** (respiratory support, visitors, notable event) use a hollow marker in `--color-border-strong`, a shape cue, not the Notes colour.
- **Feeds in light** is a dark brown (`#5b3d0a`); against Follow-ups orange it is dE 14 under protanopia and 24 under deuteranopia (was 3.5 and 3.8). In dark, Growth moved to lime (`#9be564`) so yellow Feeds and green Growth stay apart under deuteranopia (dE 20, was 8).
- **Card outline** `--color-outline` is new: 2.6:1 against the page in dark (was 1.4 with the hairline border), 2.3 in light.
- **Links** are always underlined, and the link blue moved (dark `#7cc4ff`, light `#0b4f8a`) so it is far from Twin A purple, including under colour blindness.

## Round 3 changes

- **Feeds vs Notes in light** is now in the script (`subject-feeds` vs `subject-notes`): dE 26 normal, 27 protan, 25 deutan (dark 34 / 34 / 34), well above the 15 target. The weak light pair remains Feeds vs Growth under deuteranopia (dE 14; both are labelled and carry different markers, accepted in round 2).
- **`--focus-on-fill`** (new): ring colour for filled pills, see the focus-ring rule below.
- **Section in view**: the strip chip for the section in view gets `aria-current="location"`, a raised fill, an underline and a thicker subject bar, so it is never colour alone.

## Round 4 changes

- **Navigation** is a left sidebar from 720 px and a bottom tab bar under it (one `nav`, restyled). No new colours: Overview uses `--nav-home`, each twin its identity token; fills and focus rings are unchanged (same contrast numbers as above).
- **Axis lines** on every line chart (growth charts and sparklines): `.axis-line` strokes in `--color-muted` (7.5 on dark surface, 8.0 on light), 1.5 px, with tick marks at each data point and at the labelled values.
- **IDFS dots**: numbered dots in the Feeds subject colour; the latest is filled with `--color-on-fill` text, earlier ones hollow with `--color-text` numbers. Not colour alone: size, fill and the word "Latest".

## Colour-blind check (dE76 between pairs that share a screen; 15 or more is easy to tell apart)

| Pair | Dark (normal / protan / deutan) | Light (normal / protan / deutan) |
|---|---|---|
| `subject-summary` vs `twin-a` | 68 / 58 / 52 | 70 / 56 / 53 |
| `subject-summary` vs `subject-notes` | 28 / 29 / 28 | 40 / 38 / 41 |
| `subject-feeds` vs `subject-followups` | 61 / 43 / 41 | 36 / 14 / 24 |
| `subject-feeds` vs `subject-growth` | 49 / 31 / 20 | 49 / 18 / 14 |
| `subject-feeds` vs `subject-notes` | 34 / 34 / 34 | 26 / 27 / 25 |
| `twin-a` vs `twin-b` | 79 / 44 / 32 | 81 / 50 / 39 |
| `twin-b-text` vs `subject-labs` | 22 / 17 / 16 | 17 / 15 / 16 |
| `color-primary` vs `twin-a-text` | 51 / 23 / 10 | 46 / 20 / 12 |
| `subject-brady` vs `color-critical` | 43 / 44 / 37 | 37 / 39 / 32 |

Remaining weak pairs: Twin B text vs Labs cyan (dE 16 to 22; they are labelled and never adjacent), and link blue vs Twin A purple in dark deuteranopia (dE 10; links are underlined and purple is only used for titles and the switcher).

## Rules that keep the roles apart

- **Twin identity**: Twin A = purple, Twin B = teal (by position in the config, never by name). Used only for the sidebar and tab-bar item, the tile and card edge and title, and the detail header and note-page edge. No other element uses purple or teal.
- **Primary action and links**: blue, links underlined. Never used for status or a subject.
- **Attention and follow-ups**: orange (`--color-alert`, also the Follow-ups subject). **Critical or error only**: red, used for the failed-update strip, always with a warning mark and text.
- **Subjects** (card edge, heading dot, jump chip, chart series, row and stat markers): Summary ink, Follow-ups orange, Growth green, Bradycardia pink, Feeds yellow, Labs cyan, Notes taupe. Each subject keeps its colour on the tile, the detail card, its chart and its chip.
- **Current location** is never colour-only: the current twin is filled and carries a check mark and `aria-current`; Overview is filled when current; a note page keeps its twin item filled (`aria-current="true"`) and shows a dashed "Note" badge in the page header. Each current item also has a thick accent bar (left in the sidebar, top in the tab bar), bold underlined text and, in the sidebar, a check mark.
- **Status (ok, watch, concern)**: there is no green or yellow status colour, because green and yellow are subject colours. Status is carried by an icon and text (check for updated, warning for failed), with orange as the attention tint and red for errors.
- **Charts** take their series colour from the subject of the card they sit in (`currentColor` through CSS); axis and label text use `--color-muted` through the `.axis` class and render at 12 px or more; axis lines and tick marks use the same token through `.axis-line` (round 4).
- **Focus ring**: 3 px `--color-primary` outline on links, buttons and summaries, drawn inside chips and nav items so no container clips it. On a filled nav item (current twin, Overview) the blue ring would sit on lilac or teal, so the ring there is `--focus-on-fill`, drawn inside the pill with a 2 px surface-coloured edge: ring against fill 5.3 to 12.0 (dark) and 6.4 to 9.8 (light), fill against surface at least 3.7, so the focused item reads against both.
