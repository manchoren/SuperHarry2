# Chat, model selection, and conversation management

## Problem

The chat needs a few interaction fixes, a shorter model list that remains configurable, and clearer conversation management. The navigation icons currently render heavier than the outline artwork shown in the approved reference because the navigation CSS forces SVG fills.

## User outcome

Users can write and manage conversations with predictable keyboard behavior, search and select from a bounded model picker, favorite models from a manageable catalog, and keep a personal default model across new chats. Administrators control which gateway models appear to users from application Settings.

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

8. Add a Models tab to application Settings for superusers and active members of the Administrators group. It is not visible to regular users. Administrators can enable or disable catalog entries for all users without adding provider connections or changing gateway routing. Seed current gateway models as enabled when introducing the catalog.
9. Present one searchable row per concrete gateway model. Each row has an Available/Disabled global control and a personal favorite star. Apply row changes immediately and report success or failure inline. A missing search result state retains the search field and offers a clear-search action.
10. Discover model IDs and capabilities from the gateway as today; persist administrator visibility separately from the gateway's available routes. Newly discovered routes default to enabled so existing users retain the current complete catalog; administrators can disable them in the Models tab. Remove the duplicate model-visibility page and link from Django Admin; gateway route and provider-connection management remains there.
11. Users can favorite or unfavorite each enabled concrete model from the chat model selector using an accessible star button adjacent to its name. Toggling a star does not select the model. Favorites are per user. Administrators may also change their own favorites in the Settings Models tab; both interfaces update the same preference.
12. Global availability and personal favorite state are independent. Disabling a model immediately removes all stored favorites for that model, hides the model from normal chat selection, and reports that favorites were removed. No confirmation modal is required. Re-enabling does not reconstruct removed favorites.
13. List favorites before other enabled models, then order the remaining choices alphabetically, while keeping all enabled concrete models and routing aliases accessible in the selector. If the concrete route behind `Auto` or `Free` is favorited, show that concrete route explicitly as a favorited row alongside the alias. `Auto` and `Free` remain non-starrable routing aliases.
14. Add a sticky, case-insensitive search field above the chat model list. Match model IDs and labels without changing selection. Open the picker as an approximately 44rem-wide panel, capped to the available viewport width, and center it vertically in the viewport. Place memory at the panel's top-right and shorten the adjacent search field to fit it. Bound the panel and list to the available viewport height, provide a visible vertical scrollbar, and keep reasoning and memory controls outside the list scroller. When nothing matches, leave the model list empty without adding a separate empty-state or clear-search section.
15. Opening the chat Model disclosure focuses search. Typing filters without selecting. Radio buttons, stars, reasoning, and memory controls remain independently keyboard-operable. Escape closes the disclosure and returns focus to its summary.
16. Save a model selected in a new chat as that user's preferred model for future new chats. Preserve the current `auto` behavior for existing users during migration unless a preference has been explicitly saved. A conversation's selected model remains stored on that conversation and is not overwritten by later changes to the user's default.
17. If an administrator disables the model already selected in an existing conversation, keep that model visible and usable while the conversation continues using it. Once the user changes to a different model, omit the disabled model from subsequent choices in that conversation. Do not rewrite the conversation's selection merely because the administrator disabled the catalog entry.

### Personal Settings

18. Organize personal Settings into Profile and Agent tabs. Merge the existing Security section into Profile: place profile/avatar controls and a clearly labeled password section side by side in two columns on desktop, preserving the existing password behavior. Stack those sections in one column on narrow screens. Preserve the read-only Agent guidance view under Agent, along with current profile/avatar and password permissions.

### Navigation icons

19. Render navigation icons as outline artwork using the existing shared icon sprite. Remove or scope the broad `fill: currentColor` rule that fills outline glyphs; retain required fills only for icons designed to be filled. Preserve the selected destination's blue background and its accessible active state, as shown in the approved screenshot.

## Acceptance criteria

- `Auto model is unknown` remains stored as a conversation event but is absent from the user-facing transcript.
- The preview header has a visible gap between the document title/content and the close control at desktop and narrow widths.
- A first chat submission navigates to its saved conversation on stream completion, and no `Open saved conversation` link is present. A saved conversation remains recoverable after stream failure.
- Enter submits from the message textarea; Shift+Enter inserts a newline; active skill suggestions consume Enter. Skill-search Enter behavior remains intact.
- The conversation row exposes a delete control on hover and keyboard focus. Confirmation is required, ownership is checked server-side, deletion is permanent, and deleting the active conversation leads to a valid chat page.
- The application Settings Models tab is visible to superusers and delegated Administrators, and not to regular users. It lists all concrete gateway models with search, immediate global availability controls, a synchronized personal favorite star, and visible inline feedback.
- The duplicate Django Admin model-visibility interface is absent. Existing gateway routes are enabled at rollout. Gateway routing and provider credentials remain unchanged by visibility settings.
- Users can favorite/unfavorite enabled models in chat without changing the current selection, and administrators can do the same in Settings. Favorites are user-scoped and ordered before other enabled models. Disabling a model removes all users' stored favorites for it and removes it from normal selection.
- The chat picker remains fully reachable on narrow and short viewports: its shortened search field is focused on open and aligned beside the top-right memory control, filtered results can be selected by keyboard, zero matches leave only the empty model list, its panel targets 44rem while shrinking inside the viewport, it is vertically centered, its model list has a bounded viewport and visible scrollbar, and its reasoning/memory controls remain accessible outside the scroller.
- `Auto` and `Free` remain non-starrable aliases. A favorited concrete route represented by either alias also appears as an explicit concrete choice.
- Selecting a model in a new chat updates the user's default for subsequent new chats. Existing conversations retain their stored model. Existing users retain the current default on migration.
- A model disabled during an existing conversation remains usable until the user changes away from it; after that change it is no longer selectable in that conversation.
- Personal Settings has Profile and Agent tabs. Profile presents avatar and password controls in two desktop columns and one narrow-screen column; Agent contains the existing read-only guidance.
- Navigation icons match the approved outline reference, while the selected item retains its blue background and keyboard focus remains visible.
- Chat and Settings remain usable on narrow screens and in light and dark themes, with accessible labels and keyboard operation.

## Test seams

- Django/model tests: verify transcript filtering without deleting the internal event; deletion ownership, confirmation, cascade behavior, and active-conversation redirect; Settings Models authorization and default availability; immediate row actions and error handling; removal of favorites when disabling; user-scoped favorites shared across Settings and chat; preferred-model persistence; alias/concrete-model ordering; and use of a disabled model before and after switching away.
- Controlled gateway tests: confirm catalog filtering does not change route IDs, routing, provider credentials, or capability discovery.
- Browser checks: cover Enter, Shift+Enter, active skill suggestion handling, first-send navigation and failure recovery, preview spacing, hover/focus deletion and confirmation, model search/filter/zero-match behavior, the shortened search field beside the top-right memory control for new and existing conversations, bounded scrolling, focus return, favorites and order, administrator Models Settings, merged Profile with desktop and narrow column behavior, Agent tabs, and outline navigation icons. Use synthetic accounts and routes.
- Inspect representative desktop and narrow screenshots in light and dark themes. Record local Docker validation separately from deployment or live-provider acceptance.

## Boundaries

- Administrator visibility controls which models users can newly select; they do not remove gateway routes or change provider routing.
- Model availability and personal favorites are separate settings. Disabling a model removes favorites but does not change the gateway catalog or route definitions.
- Application Settings is the user-facing model-visibility interface. Django Admin continues to own route/provider management, and this work does not add a second management surface.
- This work does not change inference credentials, provider configuration, quotas, or conversation ownership policy.
- Conversation deletion is a user-requested permanent action and must be confirmed; no recovery/retention feature is included.
- The approved screenshot is the visual reference for outline navigation icons and the selected blue background.
