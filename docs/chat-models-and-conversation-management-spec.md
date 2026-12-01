# Chat, model selection, and conversation management

## Problem

The chat needs a few interaction fixes, a shorter model list that remains configurable, and clearer conversation management. The navigation icons currently render heavier than the outline artwork shown in the approved reference because the navigation CSS forces SVG fills.

## User outcome

Users can write and manage conversations with predictable keyboard behavior, select and favorite models from a manageable catalog, and keep a personal default model across new chats. Administrators control which gateway models appear to users.

## Requirements

### Chat interactions

1. Do not render the `Auto model is unknown` conversation event in the chat transcript. Retain the event in storage for internal use.
2. Add visible spacing between the previewed document and the `Close preview` button in the file-preview header.
3. Remove the `Open saved conversation` recovery link. After the first message is accepted, navigate directly to its saved conversation when the stream completes. Preserve appropriate recovery behavior if a response fails after the conversation has been saved.
4. Pressing Enter in the message textarea submits the message. Shift+Enter inserts a newline. When a skill suggestion is active, Enter selects that suggestion instead of submitting; Enter in the skill search continues to insert an exact matching skill.

### Conversation deletion

5. Show a delete icon in each conversation row on pointer hover and keyboard focus. Give the icon an accessible name and visible focus treatment.
6. Deletion is permanent and requires a confirmation step. Enforce ownership on the server; deleting a conversation removes its dependent conversation data according to existing model deletion behavior. Do not allow deletion through client-side state alone.
7. After deleting the currently open conversation, navigate to a sensible existing destination, such as a new chat. Removing a different conversation must leave the current conversation open.

### Model catalog and preferences

8. Add a Models tab to administrator settings alongside the existing route management. Administrators can enable or disable catalog entries for users without adding provider connections or changing gateway routing. Seed current gateway models as enabled when introducing the catalog.
9. Discover model IDs and capabilities from the gateway as today; persist administrator visibility separately from the gateway's available routes. Newly discovered routes default to enabled so existing users retain the current complete catalog; administrators can disable them in the Models tab.
10. Users can favorite or unfavorite each model from the chat model selector using an accessible star button adjacent to its name. Toggling a star does not select the model. Favorites are per user.
11. List favorites before other enabled models, while keeping all enabled models accessible in the selector. Hide favorites for models disabled by the administrator.
12. Save a model selected in a new chat as that user's preferred model for future new chats. Preserve the current `auto` behavior for existing users during migration unless a preference has been explicitly saved. A conversation's selected model remains stored on that conversation and is not overwritten by later changes to the user's default.
13. If an administrator disables the model already selected in an existing conversation, keep that model visible and usable while the conversation continues using it. Once the user changes to a different model, omit the disabled model from subsequent choices in that conversation. Do not rewrite the conversation's selection merely because the administrator disabled the catalog entry.

### Personal Settings

14. Organize personal Settings into tabs for Profile, Security, and Agent. Move the existing read-only Agent guidance view to the Agent tab; place password controls under Security. Preserve current profile/avatar and password behavior and permissions.

### Navigation icons

15. Render navigation icons as outline artwork using the existing shared icon sprite. Remove or scope the broad `fill: currentColor` rule that fills outline glyphs; retain required fills only for icons designed to be filled. Preserve the selected destination's blue background and its accessible active state, as shown in the approved screenshot.

## Acceptance criteria

- `Auto model is unknown` remains stored as a conversation event but is absent from the user-facing transcript.
- The preview header has a visible gap between the document title/content and the close control at desktop and narrow widths.
- A first chat submission navigates to its saved conversation on stream completion, and no `Open saved conversation` link is present. A saved conversation remains recoverable after stream failure.
- Enter submits from the message textarea; Shift+Enter inserts a newline; active skill suggestions consume Enter. Skill-search Enter behavior remains intact.
- The conversation row exposes a delete control on hover and keyboard focus. Confirmation is required, ownership is checked server-side, deletion is permanent, and deleting the active conversation leads to a valid chat page.
- Administrators can control global model visibility from the new admin Models tab. Existing gateway routes are enabled at rollout. Gateway routing and provider credentials remain unchanged by visibility settings.
- Users can favorite/unfavorite models without changing the current selection. Favorites are user-scoped and ordered before other enabled models; disabled models do not appear as favorites.
- Selecting a model in a new chat updates the user's default for subsequent new chats. Existing conversations retain their stored model. Existing users retain the current default on migration.
- A model disabled during an existing conversation remains usable until the user changes away from it; after that change it is no longer selectable in that conversation.
- Personal Settings has Profile, Security, and Agent tabs, with the existing settings behavior preserved.
- Navigation icons match the approved outline reference, while the selected item retains its blue background and keyboard focus remains visible.
- Chat and Settings remain usable on narrow screens and in light and dark themes, with accessible labels and keyboard operation.

## Test seams

- Django/model tests: verify transcript filtering without deleting the internal event; deletion ownership, confirmation, cascade behavior, and active-conversation redirect; admin catalog visibility and default migration; user-scoped favorites; preferred-model persistence; and use of a disabled model before and after switching away.
- Controlled gateway tests: confirm catalog filtering does not change route IDs, routing, provider credentials, or capability discovery.
- Browser checks: cover Enter, Shift+Enter, active skill suggestion handling, first-send navigation and failure recovery, preview spacing, hover/focus deletion and confirmation, model favorites and order, settings tabs, and outline navigation icons. Use synthetic accounts and routes.
- Inspect representative desktop and narrow screenshots in light and dark themes. Record local Docker validation separately from deployment or live-provider acceptance.

## Boundaries

- Administrator visibility controls which models users can newly select; they do not remove gateway routes or change provider routing.
- This work does not change inference credentials, provider configuration, quotas, or conversation ownership policy.
- Conversation deletion is a user-requested permanent action and must be confirmed; no recovery/retention feature is included.
- The approved screenshot is the visual reference for outline navigation icons and the selected blue background.
