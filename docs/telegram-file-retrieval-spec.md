# Telegram file retrieval

Published as [issue #282](https://github.com/manchoren/SuperHarry2/issues/282).

This specification describes the file retrieval release. The approved [Telegram conversations specification](telegram-conversations-design.md) changes how new messages will be routed and preserves existing retrieval records and pending-request controls.

## Problem statement

A user who converted a file in SuperHarry2 should be able to ask for the original from Telegram. The user needs a clear outcome even if the process restarts, the request is ambiguous, or Telegram does not confirm delivery.

## Solution

A user links a private chat with the registered SuperHarry bot from the web application. The bot acknowledges a persisted file retrieval request, searches the linked account's conversations and conversion history, and delivers the selected file in that private chat. The application tracks progress through delivery and exposes cancellation while the request is pending.

## User stories

1. As a signed-in user, I want a single-use link to the bot so that I can connect my private chat to my account.
2. As a linked user, I want to revoke the connection from the web so that the bot loses access to my files.
3. As a linked user, I want to ask for an existing file in natural language so that I can retrieve it from my phone.
4. As a linked user, I want to refer to an earlier conversion so that I can find its original PDF or resulting DOCX without knowing its name.
5. As a linked user, I want the search to include my other conversations so that I can find files from work done on the web.
6. As a linked user, I want matching files identified by name, time, and conversation so that I can choose when the request is ambiguous.
7. As a linked user, I want to approve the DOCX as an alternative when the original PDF is unavailable so that I control which file arrives.
8. As a linked user, I want an immediate acknowledgment after the request is saved so that I know the bot has accepted it.
9. As a linked user, I want a pending request to survive a restart so that I can receive the result without repeating myself.
10. As a linked user, I want to cancel a pending request from Telegram so that a stale selection cannot trigger delivery.
11. As a linked user, I want to know when delivery is uncertain so that I can decide whether to request another send.
12. As a linked user, I want a clarification when a proposed file does not clearly match my request so that the bot holds delivery until my intent is clear.
13. As an operator, I want to verify the feature using the registered bot and a dedicated test account so that I can exercise the real flow with the existing bot.

## Implementation decisions

- Create the link from an authenticated web session. Use a short-lived, single-use challenge and bind the Telegram identity and private chat to the account. Revocation invalidates the link and prevents pending requests from sending. Use shared web components for the linking and revocation controls.
- Resolve conversion references from account-scoped conversion history and file metadata. Keep the original Input file distinct from its Conversion artifact. Recheck current access and file availability immediately before delivery.
- Persist the request and its inbound update identity before acknowledging it. Save the original intent, verified progress, selections, and delivery outcome so that an interrupted worker can resume without relying on model context. Repeated inbound updates and callbacks must not create additional work or deliveries.
- Provide a Cancel action in the acknowledgment. A cancellation that wins before dispatch blocks the send. Once dispatch begins, report the confirmed or uncertain outcome. Resume from verified progress with bounded retries when safe. Require an explicit resend request after an uncertain delivery, and do not mark the request delivered until Telegram acknowledges the document.
- Prepare one review point before dispatch. Supply the original request, proposed file, and matching evidence. Support proceeding or holding for clarification. A hold keeps the file unsent until the user resolves it. The application enforces ownership, cancellation, and delivery state. The initial review uses application checks.
- Use the same registered SuperHarry bot for manual acceptance and live use, with a dedicated test account and one active receiver at a time. Start Docker acceptance with long polling when the bot has no webhook. Check for an existing receiver before taking over updates. Document configuration with a placeholder in the environment example and keep the token in private runtime configuration.

## Testing decisions

- Exercise the authenticated web linking and revocation endpoints and the application boundary that receives Telegram updates. Simulate Telegram at its transport boundary while exercising persisted state, recovery, and authorization. Follow existing account lifecycle, file download authorization, and skill recovery tests for observable assertions.
- Cover expired and reused links, private chat enforcement, cross-owner isolation, revocation, duplicate updates, unique and ambiguous matches, missing originals, alternate DOCX confirmation, and stale selections after cancellation.
- Exercise process restart after acknowledgment, safe retry and exhausted retry, review hold before dispatch, cancellation during processing, confirmed delivery, and uncertain delivery with explicit resend. Verify that an agent's text alone cannot mark delivery complete.
- In Docker, convert a synthetic PDF through the web using the dedicated test account. Link that account to a private chat with the registered SuperHarry bot, request the original in Telegram, and verify that the document received is the original PDF. Record simulated and live acceptance evidence separately.

## Out of scope

Email, group and channel chats, uploads from Telegram, new conversions from Telegram, general script execution, and running a second review agent.

## Further notes

This is the first delivery under [issue #151](https://github.com/manchoren/SuperHarry2/issues/151). Telegram deep links support the account-linking flow, and long polling requires an inactive webhook. [Deep linking](https://core.telegram.org/bots/features#deep-linking) · [Receiving updates](https://core.telegram.org/bots/api#getupdates)
