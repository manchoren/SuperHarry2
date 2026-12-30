# Issue 331 Mermaid rendering validation

Issue #331 adds local, safe Mermaid rendering to web chat assistant responses.

## Acceptance evidence

- Completed Mermaid fences render locally while streaming continues. Incomplete fences remain readable as source until the closing fence arrives.
- Mermaid uses the bundled local `mermaid.min.js` asset. Supported diagram syntax comes from that pinned bundle.
- Mermaid uses strict rendering and theme-aware initialization. Click actions and executable or external resource syntax are rejected or stripped.
- Diagram source length, line count and statement complexity are bounded. Failure and oversized cases preserve the Mermaid source and show a subtle error.
- Chromium smoke coverage exercises a representative flowchart, an incomplete sequence diagram, unsafe input, an oversized block and theme refresh.

## Commands

```text
python -m django test tests.test_assistant_mermaid
python -m tests.assistant_mermaid_smoke
node --check superharry/static/superharry/chat.js
python -m django test tests.test_chat
```
