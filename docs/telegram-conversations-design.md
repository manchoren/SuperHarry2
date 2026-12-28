# Telegram conversations specification

Published as [issue #291](https://github.com/manchoren/SuperHarry2/issues/291).

This approved design extends the [Telegram file retrieval integration](telegram-file-retrieval-spec.md) into a channel for regular SuperHarry2 conversations. The retrieval specification documents the existing feature.

## Conversation titles

New and reset conversations keep their initial label until the first regular user message triggers the [shared title generation rules](architecture.md). Use the linked account's interface language and the model route used for that message. Commands and duplicate updates do not trigger title requests. Show the saved title in conversation lists and keep it out of the Telegram reply.

## Problem

Users can retrieve files from conversion history in Telegram. They need to use the same agent and conversation capabilities they already have in the web app, with control over their Telegram conversation history and model selection.

## Linking and routing

Keep one verified private Telegram chat per account. Existing links continue to work. Route new free-text Telegram messages to the active SuperHarry2 conversation using the regular chat submission pipeline. Create a conversation on the first message when none is active. Preserve existing file retrieval records and the controls for pending retrieval requests. The agent can look up and deliver files through the account's existing capabilities.

SuperHarry2 selects the conversation's model route and calls OmniRoute. Telegram sends updates to SuperHarry2 and receives replies through the bot API.

## Conversation settings

- Telegram Settings lists the account's Telegram conversations, identifies the active conversation, and allows the user to create, open, switch, and delete conversations. Each opens as a regular conversation in the web app.
- The web sidebar shows a Telegram icon on the right of the conversation currently selected by the account's verified private Telegram chat. The icon follows the active selection and disappears after revocation. The existing status poll refreshes it after a switch, reset, or unlink.
- Use the regular model catalog and selection validation. The Telegram settings picker changes the active conversation's saved model. Switching conversations restores that conversation's model. A new conversation uses the current Telegram selection.
- `/reset` creates and activates a conversation with empty history. It carries forward the selected model and saved-memory setting, keeps the old conversation available, and confirms the switch in Telegram.
- Apply the regular conversation deletion confirmation and behavior. Deleting the active conversation clears the selection. The next ordinary message creates a conversation unless the user has selected one.
- Switching or resetting applies to future messages. An in-progress reply stays with its original conversation. Identify that conversation in the Telegram reply if the active conversation changed.

## Open web conversation

When the linked conversation is open in a visible browser tab, use the existing five-second status poll to refresh the transcript as Telegram messages arrive and replies finish. Check again when the tab becomes visible. Show the saved prompt and reply without a page reload, even if both arrived between polls or another tab already marked the reply as seen.

Preserve the unsent draft and defer transcript replacement while the browser is submitting or streaming a turn. Ignore stale responses after a conversation switch. Refresh the visible transcript before marking a new reply as seen. If the refresh fails, retry on a later poll.

## Access and approvals

Run as the linked account, with the same skill access, tools, memory rules, usage quotas, and limit of one active response per conversation as web chat. For the first release, send users to the existing web approval flow when approval is required and wait for the account owner's decision. Recheck account and link access before executing approved actions and delivering replies or files. Unlinking or account suspension blocks new Telegram turns and pending Telegram deliveries. Saved conversations remain subject to the regular account access and deletion rules.

## Delivery and runtime

- Support incoming text, incremental text replies split when necessary, and authorized outgoing files. Store the full answer in the SuperHarry2 transcript. Incoming uploads and voice messages are outside the first release.
- Repeated Telegram updates resolve to the original submission. Persist delivery failures and retry delivery separately from inference.
- Manage one receiver per bot as part of deployment. Use long polling for local Docker and support the Django webhook for HTTPS deployments. The configured receiver starts with the deployment and comes back after a restart.

- Send preceding assistant text when a tool starts, followed by a separate running status. Edit that status using its Telegram message ID when the outcome arrives. If editing is unavailable, send the outcome separately. Continue with the next text segment in order.
- Show only the public tool label and state in Telegram status messages. Keep reasoning, parameters and raw results out of these messages. Recheck account and link access before sending progress. Preserve web approval requirements.
- Store the full answer in the Conversation. Split long text at delivery time and skip identical confirmed segments on retry. A replacement answer after approval must still reach the user.

## Live acceptance

Use the configured bot and a linked test account to verify an ordinary agent reply, a follow-up using the same conversation history, and a fresh conversation after `/reset`. Keep the same conversation open in the browser with an unsent draft while sending the follow-up from Telegram. Confirm that the prompt and completed reply each appear once without reloading and that the draft remains intact. Verify delivery of a named file that the account can access. Verify that a tool requiring approval pauses and resumes through the web approval flow. Record live Telegram results separately from automated or simulated checks.

During a tool-assisted turn, check that the status follows the introductory text, changes in place and precedes the next paragraph. Compare the order with reopened web history.

## Automated acceptance checks

1. **Receiver and chat submission.** Exercise the webhook and polling adapter with simulated Telegram, using persisted accounts, links, conversations, and submissions. Verify shared admission and quota checks, model routing, conversation context, one account-wide active response, and a single submission when an update is replayed.
2. **Telegram Settings.** Exercise the authenticated UI for listing, creating, opening, switching, selecting a model, and confirming deletion. Verify owner scoping at the server boundary and next-message behavior after deleting the active conversation. Verify `/reset` preserves the previous history, carries settings forward, and leaves an in-flight reply with its original conversation.
3. **Permissions and delivery.** Exercise the real approval and ownership checks with simulated inference and Telegram transport. Verify approved and denied tool actions, account suspension and link revocation during pending work, authorized file access, splitting long replies, and retrying an undelivered reply without creating a second model turn.
4. **Docker runtime.** Verify a configured receiver starts and recovers after restart, and that only one receiver is active per bot. Exercise existing links and pending retrieval state across the upgrade. Run live acceptance independently against the configured bot.
5. **Open web conversation.** In a browser, save an incoming prompt and an in-progress reply from another session. Verify the prompt appears, then complete the same reply and verify the transcript updates without duplicates or draft loss. Also check a turn completed between polls, returning to a hidden tab, and a refresh that overlaps a local stream.
6. **Tool progress.** Simulate a failed search followed by fallback text and a successful action. Verify the message order, edits to the original status IDs and fallback when editing fails. Retry an unconfirmed final segment and verify that confirmed text and tool actions do not repeat.
