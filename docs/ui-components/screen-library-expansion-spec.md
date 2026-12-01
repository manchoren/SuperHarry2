# Complete screen catalog and reusable UI patterns

## Related work

- The shared design-system rollout in [issue #80](https://github.com/manchoren/SuperHarry2/issues/80) is complete.
- The global catalog review in [issue #106](https://github.com/manchoren/SuperHarry2/issues/106) is complete and recorded in [`review-2026-11.md`](review-2026-11.md).
- The contextual-navigation and component-alignment work in [issue #99](https://github.com/manchoren/SuperHarry2/issues/99) is complete.
- Composer and table behavior in [issue #90](https://github.com/manchoren/SuperHarry2/issues/90) and the skill-highlight correction in [issue #107](https://github.com/manchoren/SuperHarry2/issues/107) are complete. Their accepted behavior remains authoritative for the Chat example.
- [Issue #108](https://github.com/manchoren/SuperHarry2/issues/108) and its implementation child [#109](https://github.com/manchoren/SuperHarry2/issues/109) are open for a File history screen refresh. This specification does not replace or change their scope.

## Problem

The development catalog demonstrates Chat, Schedules, Accounts, and shared component snippets, while the application has many other screen families and secondary views. Contributors have to infer how the shared visual language applies to Memories, Skills, Files, CSV, Settings, account workflows, and access screens. Some repeated structures are also composed differently across templates. On narrow screens, wide tables use horizontal scrolling or feature-specific row layouts, so there is no single reusable compact-row pattern to use where a full-width table is difficult to scan.

The Chat specimen is stale: it shows memory disabled by default, separates controls whose current approved behavior is grouped inside Model, and does not demonstrate bounded model search. The Settings specimen also retains the superseded Profile/Security split and lacks the administrator-only Models state.

## User outcome

Users see a coherent interface across the application. Contributors can find a representative mockup for each screen, reuse shared building blocks, and compose those blocks for each page's purpose without forcing every screen into the same layout.

## Scope

Expand the development catalog and reusable first-party UI patterns for all user-facing application screens. Exclude Django Admin. Preserve the existing application navigation, workflows, authorization, content semantics, and domain behavior.

The catalog contains a representative synthetic specimen for each distinct user-facing screen/template, grouped by feature family. Variants rendered by the same template appear as additional states within that screen specimen when they materially change content, available actions, or visual hierarchy.

Cover these screen families:

- **Chat:** new and existing conversations, composer, attachments, conversation files, streaming/waiting, incomplete reply and retry states.
- **Inputs and files:** input list and detail; file history, file detail, conversation files, audit, and deletion review/confirmation.
- **Schedules:** list and detail, including scheduled, completed, canceled, and needs-user-input states.
- **Memories:** list, detail, create/edit form, and delete confirmation.
- **Skills:** catalog, repository/read-only detail, owned skill detail and draft form, execution result, and representative browser consent/control states.
- **CSV:** previous results, summary success, pending/running, and failure states.
- **Settings:** profile/avatar and password sections arranged in two desktop columns with a one-column narrow layout, agent guidance, and the administrator-only Models section.
- **Accounts:** list and filters, detail, create/edit, audit, password reset, lifecycle result, deletion, and pending-deletion states available in the application.
- **Access:** sign-in and required password change, including validation feedback.

## Decisions

1. **Use the catalog as an implementation guide.** Add screen-level examples alongside the existing component specimens in `docs/ui-components/index.html` and its application catalog counterpart, `superharry/templates/ui_component_catalog.html`. Keep their examples aligned.
2. **Keep shared building blocks reusable and page composition contextual.** Use shared CSS and Django template includes for repeated structure or behavior. Introduce or extract a building block when it is reused; keep feature-specific CSS scoped to interactions or layouts unique to a feature. Pages may arrange the same components differently when their tasks require it.
3. **Build on the existing first-party component system.** Reuse `superharry/static/superharry/components.css`, its design tokens, and the shared outline icon sprite. Do not require a frontend framework migration. No new third-party UI dependency is presumed.
4. **Use a shared compact-row presentation for wide data lists on narrow screens.** For tables whose columns or actions are difficult to scan at a narrow viewport, present each record as a compact labeled block using reusable styles/markup. Keep all record values and actions available. Simple tables that remain readable may stay tabular. Do not copy a separate responsive-table implementation into every feature stylesheet.
5. **Keep Chat examples current.** The new-conversation example shows memory enabled by default, with the user able to opt out before the first message. Model, supported reasoning, and the memory toggle follow the approved Model disclosure behavior; existing conversation memory is read-only. The model picker targets 44rem, shrinks to the available viewport, is vertically centered, and keeps a bounded model-list scroll region with favorites first. The memory control occupies the top-right and search is shortened beside it. Search filters the list in place; zero matches leave an empty list without a separate no-results or clear-search section. Reasoning and memory controls remain outside the scroller. Preserve the approved active-model label, skill mentions, attachment controls, and current message composer behavior.
6. **Use only synthetic content.** Example accounts, conversations, files, memories, skills, and task results must be invented and must not be copied from a real account.
7. **Preserve product boundaries.** Do not change ownership checks, workflows, model routing, data access, destructive-action semantics, or status meanings. Show the Models settings tab only to superusers and delegated Administrators. Do not redesign Django Admin, the application icon rail, or the conversation list.
8. **Keep shared patterns accessible and theme-aware.** Preserve semantic labels and relationships, keyboard operation, visible focus, light/dark/system themes, reduced-motion behavior, and narrow layouts.

## Acceptance criteria

- Every in-scope user-facing screen family above has a catalog specimen. Each distinct screen template has a representative example; materially different states for the same template are shown where they affect actions or hierarchy.
- The catalog's Chat example matches the current approved composer and memory behavior, demonstrates the approximately 44rem, viewport-centered searchable model picker with a shortened search field and top-right memory control, bounded model selection, and per-model favorite controls, leaves an empty list without a separate section for zero matches, and does not repeat the stale unchecked-memory example.
- The Settings example merges avatar and password under Profile in two desktop columns and one narrow-screen column, keeps Agent separate, and includes an administrator-only Models specimen with model search, global Available/Disabled controls, a personal favorite star, immediate feedback, and an empty-search state.
- New shared building blocks include a synthetic example and copyable markup. Reused elements have a common visual contract while allowing page-specific composition.
- Wide data lists can use one shared compact-row presentation at narrow widths. It keeps record labels, values, and actions understandable and usable, and does not introduce page-level horizontal overflow. Short, simple tables may remain tables.
- Catalog and application specimens use the existing first-party tokens, stylesheet, and icon sprite. Their examples stay aligned.
- The examples are usable at desktop, tablet, and narrow widths, in light and dark themes, with keyboard navigation and visible focus. Relevant reduced-motion behavior is retained.
- Django Admin remains outside scope. Application Settings contains the administrator-facing catalog controls; the catalog and specimens preserve the current role boundaries and gateway-routing behavior.
- The opt-in development catalog remains disabled by default and uses synthetic examples only.

## Test seam

- Extend the existing catalog/browser coverage or add a focused catalog smoke using synthetic data. Verify every expected screen-family section, the current Chat contract including the shortened search and top-right memory row, the merged Profile and administrator Models states, component example/markup pairing, and the compact-row examples.
- Inspect the catalog and representative application screens at desktop, tablet, and narrow viewports in light and dark themes. Check keyboard access, visible focus, reduced motion, page overflow, row/action readability, and representative accessibility with the existing axe approach.
- Use the existing focused application browser smokes as regression coverage for affected real screens; update a focused smoke only where adoption changes an observable UI behavior. Use isolated synthetic data and a controlled gateway if a chat state requires one.
- Keep catalog and focused browser checks separate from deployment, live-provider, or production acceptance.

## Out of scope

- Redesign or behavior changes to the remaining Django Admin route/provider interface, the application navigation rail, or the conversation list.
- Changes to domain logic, authorization, ownership, status semantics, routing, or destructive-action policy.
- Reopening completed issue acceptance for #80, #90, #99, #106, or #107.
- Replacing the active File history work in #108/#109.
- A frontend framework migration or externally hosted fonts.

## Notes

This specification records a new owner decision to expand the catalog from a component reference into a screen-level guide. The catalog does not supersede later approved product behavior or the screen-specific requirements in existing feature specifications.
