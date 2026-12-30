# Assistant response formatting

## Problem Statement

Web chat displays assistant responses as plain text. Users must decipher Markdown punctuation, align tables mentally and move formulas or diagrams into other tools to read them. This affects both live answers and saved conversations.

## Solution

Render Markdown, math and interactive diagrams directly in web chat. Keep the exact original answer available for inspection and reuse.

## User Stories

1. As a web chat user, I want to read formatted answers from every model route, so that I can switch models without changing settings.
2. As a web chat user, I want to see formatting while an answer streams, so that I can read it before generation ends.
3. As a web chat user, I want to reopen older conversations with the same formatting, so that I can use past answers immediately.
4. As a web chat user, I want to distinguish headings, emphasis, quotes and lists, so that I can scan long explanations.
5. As a web chat user, I want to read tables and task lists, so that I can compare results and follow plans.
6. As a web chat user, I want to open safe links deliberately, so that I control which external sites I visit.
7. As a web chat user, I want to read highlighted code with a language label when available, so that I can identify examples quickly.
8. As a web chat user, I want to copy one code block with confirmation, so that I can reuse it without markup.
9. As a web chat user, I want to see inline and display equations, so that I can follow mathematical explanations.
10. As a web chat user, I want to see Mermaid source until its fence closes, so that I can follow a diagram as it arrives.
11. As a web chat user, I want to view completed Mermaid diagrams immediately, so that I can understand relationships while the answer continues.
12. As a web chat user, I want to expand, zoom, pan and reset diagrams, so that I can inspect dense diagrams.
13. As a web chat user, I want to switch a diagram to source and copy it, so that I can edit it elsewhere.
14. As a web chat user, I want to download a diagram as SVG or PNG, so that I can reuse it in documents.
15. As a web chat user, I want to switch a single response between rendered and raw views, so that I can inspect its exact Markdown.
16. As a web chat user, I want to copy the original response from either view, so that I can preserve its formatting elsewhere.
17. As a web chat user, I want to keep partial answers readable after interruption, so that I can recover useful work.
18. As a web chat user, I want to see diagrams and code adapt to my theme, so that I can read them in light and dark modes.
19. As a web chat user, I want to scroll wide tables and code independently, so that I can read the surrounding text on a phone.
20. As a web chat user, I want to operate controls with the keyboard, so that I can navigate without a pointer.
21. As a web chat user, I want to read source when rendering fails, so that I can still use the rest of the answer.
22. As a web chat user, I want to render locally without third-party requests, so that my conversation stays private.
23. As a web chat user, I want to inspect untrusted answers and exports safely, so that model output cannot initiate actions on my behalf.

## Implementation Decisions

Show Markdown by default for new and historical assistant responses across all models and providers. Render progressively during streaming. Preserve the original text for storage and copying. Existing conversations need no migration. Leave user messages, reasoning, tool activity, Telegram delivery and model instructions unchanged.

Support headings, emphasis, bold, strikethrough, lists, task lists, tables, blockquotes, rules, links, inline code and fenced code. Display raw HTML as text, allow safe links and prevent automatic remote image loading. Render inline and display math with locally bundled KaTeX. Render Mermaid diagrams.

Each response has a Rendered / Raw Markdown toggle and a Copy response action that copies the original Markdown. Highlight code and provide a language label when known, a Copy button and confirmation feedback.

Use shared theme tokens, compact headings, readable spacing, subtle table borders and distinct blockquotes. Support both themes and keep horizontal scrolling inside wide tables and code blocks.

### Mermaid diagrams

Support every diagram type available in the bundled Mermaid version. While a fenced Mermaid block is streaming, show its source until the closing fence arrives. Render the completed block without waiting for the response to finish. Use the current theme and refresh diagrams when the theme changes.

Each diagram supports fullscreen viewing, zoom in and out, pan, reset view, switching between diagram and source, copying the Mermaid source, and downloading the diagram as SVG or PNG.
The viewer keeps every diagram state independent, exposes localized keyboard-operable controls, restores focus to the diagram opener after exit, supports pointer and keyboard panning and respects reduced-motion preferences. Source copying reports feedback and copies the exact Mermaid text.

### Offline rendering and safety

Bundle the Markdown parser, syntax highlighter, KaTeX, Mermaid and their required assets locally. Rendering must work without a CDN, external rendering service or external resource requests.

Treat all model output as untrusted, including content in exported SVG files. Disable executable HTML, unsafe URLs, Mermaid click actions and external resource loading. Limit diagram complexity to keep the browser responsive.

### Rendering failures

Preserve the original source for any block that cannot be rendered, including diagrams that exceed the complexity limit. Show a subtle error beside invalid diagrams and formulas. Keep the remaining response readable and its controls functional.

Apply the same presentation to streamed updates, history refreshes and reopened conversations. Keep original response text separate from the rendered view and from interleaved activity. Use shared accessible controls with keyboard focus, localized labels and reduced-motion support.

### Original response view

Each assistant response starts in Rendered view and keeps an independent Rendered / Raw Markdown choice. Raw Markdown shows the answer source only, outside reasoning, tool activity and controls. Copy response copies that source, including partial text retained after interruption, and reports success or failure. Streaming appends text only to the answer source and never introduces reasoning or tool events into it.

## Testing Decisions

Test observable behavior with deterministic answers through two existing interfaces. Avoid assertions about parser internals or generated markup structure.

- Extend Playwright chat smoke checks. Stream an answer in chunks splitting Markdown delimiters, math and Mermaid fences. Verify readable intermediate output, diagram rendering only after closure, consistent history refresh and reload, independent raw views, exact clipboard content and copy feedback.
- Exercise formatting, keyboard navigation, fullscreen focus return, zoom, pan, reset, theme changes, reduced motion and narrow layouts. Check that downloaded SVG and PNG files open and depict the diagram. Cover representative diagram families and verify supported types against the bundled version.
- Block and record external requests. Verify local rendering, inert HTML and unsafe links, no remote image fetches or diagram actions, and safe SVG exports. Exercise malformed math, invalid diagrams and complexity limits alongside valid content. Verify the page stays responsive.
- Extend Django chat submission and history tests. Compare streamed text with persisted and reloaded source after completion, interruption and retry. Include whitespace, literal HTML, Unicode and interleaved tool activity. Verify user text and activity stay separate and original content survives unchanged.


Result: 2 tests passed in `0.044s` on the verification rerun.

The Docker, deployment and live-provider boundaries remain unresolved. Docker Desktop Engine `29.9.3` was detected, but `python -m tests.compose_smoke` stopped in environment setup because `/run/secrets/workspace_worker_token` was a directory. No deployment or live-provider credentials were exercised. The broad Django chat and chat-turn suite was not passing on this revision and is not acceptance evidence.

## Out of Scope

Changes to Telegram delivery, user message formatting, reasoning, tool activity, model prompts, provider configuration and historical data migration.

## Further Notes

The feature applies to web chat across all model routes. Offline rendering refers to formatting existing content without external dependencies. It does not require offline inference.
