# File history screen refresh

## Problem

The File history screen's controls are spread across a flexible toolbar. The user filter, administrative audit action, and period-based deletion controls do not read as related tasks; at desktop widths the deletion controls are pushed to the far edge and leave uneven empty space. The rest of the screen also needs a complete visual review so the table, empty state, row actions, and pagination feel like one coherent screen.

## User outcome

Users can locate files and understand the available actions at a glance. Administrators can distinguish filtering and audit navigation from destructive period-based deletion. The screen follows the first-party patterns demonstrated in [`ui-components/index.html`](ui-components/index.html) while preserving its file-specific content, permissions, and behavior.

## Requirements

1. Use the component catalog as the visual reference for page heading, grouped actions, fields, buttons, tables, empty states, and narrow-screen cards. Reuse shared components and design tokens where they fit; keep any unique styling scoped to File history.
2. Organize the administrator toolbar into a clear filtering/audit area and a visually distinct period-deletion area. At desktop widths, keep the user selector and its submit action together, with the administrative audit action grouped alongside. Give the deletion area a clear destructive-action label or heading, its period selector, the existing review action, and concise contextual guidance.
3. At narrow widths, stack toolbar areas in a deliberate order. Make controls easy to scan and operate without horizontal overflow. Do not rely on large empty areas or auto-pushing a destructive form to the far edge.
4. Review the complete file list presentation: table headings and column proportions, file and conversation text wrapping, owner/date information, row action grouping, keyboard access, and the empty state. Preserve the existing desktop table and mobile card/list behavior where appropriate; refine either as needed for readability and consistency.
5. Review pagination placement and appearance so it is visually associated with the list, remains understandable when there is one page or no files, and retains selected-owner state when navigating pages.
6. Preserve all current product behavior and security boundaries: administrator and regular-user visibility, server-side ownership and permission checks, user filtering, file details/downloads, per-file deletion, period selection, the requirement for an administrator to select a user before period deletion, confirmation of the affected files, and administrative audit recording. A presentation change must not weaken or bypass these checks.
7. Keep explanatory file-specific notes, including unknown dates and generated-version group deletion, accurate and adjacent to the relevant list or deletion action.
8. Preserve accessible labels and semantics, keyboard operation, visible focus, light/dark theme support, and representative responsive behavior. Use shared components; do not add a new reusable pattern unless the screen requires one, in which case add a synthetic example and copyable markup to the component catalog in the same change.
9. Do not redesign Django Admin or change file retention, ownership, deletion, confirmation, or audit policy.

## Acceptance criteria

- At desktop width, the user filter and administrative audit are visually grouped, and period-based deletion is clearly separated and identified as destructive. The toolbar has deliberate alignment and spacing with no large accidental gaps.
- At narrow widths, the toolbar stacks in a logical order, controls remain readable and operable, and the page has no horizontal overflow caused by the toolbar.
- The table has a clear hierarchy and readable columns; long file and conversation names wrap without obscuring values or actions. Row actions remain grouped and keyboard-accessible.
- Empty results have a clear, styled message with appropriate table semantics and no misleading pagination controls.
- Pagination is visually associated with the file list, clearly states the current page, and preserves the selected owner when moving between pages.
- The note about unknown file dates and generated-version groups remains accurate and visible near the relevant action context.
- Existing permission, ownership, filtering, download, individual deletion, period-deletion review/confirmation, and administrative audit behavior is unchanged. Existing security and view tests continue to cover these contracts.
- Desktop and narrow layouts work in light and dark themes with visible keyboard focus and representative accessibility checks.
- The implementation reuses catalog patterns and adds a catalog specimen only if it introduces a reusable pattern.

## Test seam

- Use synthetic accounts and files in the focused File history browser smoke. Cover a regular user and an administrator with no selected owner, a selected owner, files present, no files, one and multiple pages, long file/conversation names, and uploaded/generated entries. Verify the desktop and narrow layouts in light and dark themes, visible keyboard focus, semantic empty state, toolbar grouping, wrapping, and pagination state preservation. Inspect screenshots of the full screen at representative desktop and narrow widths.
- Retain or extend the existing Django/view tests for ownership, administrator visibility, selected-owner filtering, downloads, individual deletion, period-deletion selection requirements, confirmation binding, and administrative audit recording. These behavior checks are regression guards; the spec does not authorize changing those contracts.
- Run the focused browser and Django checks using isolated synthetic data as prescribed by the implementation guide. Record local results separately from deployment or production acceptance.

## Boundaries

- This is a screen-level visual and usability change. It does not change authorization, file lifecycle, deletion semantics, confirmation requirements, audit contents, retention, or Django Admin.
- The component catalog is the design reference; its sample copy and content are not product requirements for this screen.
- No new reusable component is presumed. If implementation reveals a genuinely reusable pattern, update the catalog and include synthetic data and copyable markup in the same change.
