description: Design clean, responsive, high-craft UI across web, app, and CLI/TUI.
---
Build purposeful, readable, responsive interfaces — never raw defaults or generic template slop.

1. Inspect before designing:
   - Check existing UI files, themes, design tokens, or CSS variables first via `search_text`/`read_file`. Extend existing tokens instead of inventing a competing style.
   - Define the target surface (web, desktop/mobile app, or CLI/TUI), user goal, and ONE primary action per screen before writing code.

2. Establish a compact design token set up front (no scattered magic numbers):
   - **Color (60 / 30 / 10):** 60% neutral background, 30% elevated surface/chrome/border, 10% single accent + semantic `success`/`warning`/`danger`. Favor slightly warm or cool tinted neutrals over harsh `#000`/`#fff`.
   - **Spacing (4px/8px grid):** Stick to `4, 8, 12, 16, 24, 32, 48`. Keep inner card padding `>= 12-16` and outer screen margins `>= 16-24`.
   - **Typography (~1.25 scale):** Caption `12`, body `14-16`, section `18-20`, title `24-32`, display `36-56`. Max 2 font families; use tabular/mono numerals for stats, timers, prices, and tables.
   - **Shape & depth:** Pick one corner-radius family (`6-8` crisp, `12-16` soft, `999` pills). Separate layers with subtle tonal shifts or 1px low-alpha borders before reaching for shadows or glows.

3. Hierarchy, layout, and responsiveness:
   - Make one focal element unmistakable via size, contrast, and whitespace; demote secondary metadata with lower contrast/weight rather than unreadable tiny text.
   - Aim for 25-40% open whitespace. Prefer spacing/proximity over heavy divider lines or box-inside-box clutter.
   - Align edges strictly on shared grid lines. Design fluidly for narrow (~360-430px phone), medium (~768px tablet), and wide (1280-1920px desktop) viewports.
   - Handle dynamic text safely: wrap prose (`50-75` char max line width, `1.4-1.6` line-height) and truncate single-line labels with ellipsis instead of overflowing or overlapping.

4. State completeness and interaction feel:
   - Style every interactive state: `default`, `hover`, `pressed/active`, `focus-visible`, and `disabled`.
   - Cover every data state: `loading`, `empty` (with a clear next action), `error` (actionable), and `populated`.
   - Hit targets: `>= 44x44` on touch/mobile, `>= 32px` tall on desktop. Never rely on color alone for status — pair with icon or text.
   - Motion: fast and purposeful (`120-180ms` ease-out micro-interactions, `200-320ms` panels/modals). Animate only transform/opacity/position; avoid gratuitous bounce or blocking loops.

5. Anti-slop rules (avoid unless explicitly requested):
   - No default purple-blue neon gradients, glowing borders on every card, or harsh high-saturation fills competing for attention.
   - No nested identical bordered boxes, dead controls, fake placeholder metrics, or unstyled engine defaults.

6. Platform playbooks:
   - **Web (HTML/CSS):** Semantic landmarks, `:root` CSS custom properties, Flexbox/Grid, `clamp()` fluid sizing, visible keyboard focus, `prefers-reduced-motion`.
   - **CLI / TUI:** Query terminal width and truncate every row so nothing wraps unexpectedly. Use 1-2 accent colors + dim metadata, consistent column alignment, and a concise key-hint footer. Keep plain-ASCII fallback in mind if encoding is restricted.
   - **Desktop / Mobile Apps:** Use relative/constraint-based layouts with safe-area insets (notches, taskbars, status bars), intrinsic text sizing with padding, reusable style tokens, fast ease-out transitions (`0.15-0.25s`), and `>= 44px` touch targets. Keep presentation logic separate from business/data state.

7. Verification checklist (especially when running without screenshot vision):
   - Check contrast mathematically (`>= 4.5:1` body text, `>= 3:1` large text and essential icons/borders).
   - Verify no clipped, zero-size, or overlapping elements programmatically (e.g., DOM bounding rects, layout bounds across desktop + mobile aspect ratios, or terminal column width assertions).
   - Test long strings, empty states, narrow widths, and runtime console errors before finishing.
