# Issue #286 Telegram file retrieval validation

## Environment

- Local worktree: `C:\SuperHarry2-worktrees\issue-286`
- Branch: `copilot/issue-286-docker-telegram-live-validation`
- Docker Desktop: 4.100.1
- Docker Engine: 29.9.3
- runc: 1.5.3
- containerd: 2.4.2
- Docker Compose: v5.7.1

## Private Telegram configuration

Do not commit or print a real bot token. Copy `.env.example` locally, set
`TELEGRAM_BOT_USERNAME` for the registered bot, and keep the BotFather token in
a private file outside Git:

```text
TELEGRAM_BOT_TOKEN_PATH=C:\private\superharry\telegram_bot_token
```

The Compose secret is mounted at `/run/secrets/telegram_bot_token`. The Django
container reads it through `TELEGRAM_BOT_TOKEN_FILE`; the live receiver script
also accepts `--token-file` or `TELEGRAM_BOT_TOKEN_FILE`. `.env.example`
contains placeholders only.

Before starting long polling, the live receiver checks `getMe` and
`getWebhookInfo`. An existing webhook or a second receiver lock blocks startup.
It uses one atomic receiver lock and never deletes an existing webhook
automatically.

## Synthetic Docker evidence

Build the isolated converter and run the retrieval smoke with an in-memory
database:

```powershell
docker build --target skill-converter-worker -t superharry-skill-converter-worker:local .
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_DATABASE_PATH=":memory:"
$env:DJANGO_SECRET_KEY="synthetic-telegram-validation-key"
python -m tests.telegram_retrieval_docker_smoke
python -m django test tests.test_telegram_live_validation tests.test_telegram_retrieval tests.test_telegram_link
```

The smoke used a valid synthetic PDF, the real `superharry-skill-converter-worker`
Docker image for PDF-to-DOCX conversion, and a generated DOCX ZIP artifact.
It used an account-private Telegram link fixture, public Proceed authorization,
and a simulated delivery transport. The smoke fails closed unless the real
converter reports completion and returns exactly one valid DOCX ZIP. The sent
and returned original-PDF SHA-256 values matched.

DOCX validation requires an openable ZIP, `[Content_Types].xml`,
`word/document.xml`, a clean `ZipFile.testzip()` result, and only expected DOCX
top-level structure. Malformed, truncated, PK-only, and out-of-structure
artifacts are rejected. Unit coverage includes valid structural ZIP acceptance
and rejection of malformed/truncated/PK-only payloads.

This evidence is simulated and Docker-local. It does not claim live Telegram
delivery.

## Live receiver command

```powershell
python scripts/telegram_live_validation.py `
  --token-file C:\private\superharry\telegram_bot_token `
  --lock-file C:\private\superharry\telegram-live-validation.lock `
  --iterations 30 `
  --timeout 20 `
  --report issue-286-live-evidence.json
```

The live command performs Bot API preflight, then one long-polling receiver.
Its `send_document` path downloads the Telegram copy and compares bytes and
SHA-256 with the file sent to the registered bot. The command succeeds only
when at least one live update and at least one delivered document are observed
and a downloaded document matches the sent original-PDF bytes. Zero updates,
zero deliveries, or mismatches return `blocked` or `failed`; they never return
`live_polling_complete`. Live evidence must be written separately and must
include the bot username and matching result, without any private token.

The live receiver fails closed for missing or unreadable token files. During
preflight, `getMe` is required and, when `TELEGRAM_BOT_USERNAME` is configured,
its returned username must match exactly. A wrong bot or missing `getMe`
username blocks startup. Error and report output contain no private bot token.

## Live acceptance status

Live bot credentials and a dedicated test account/private chat were not
available in this worktree session. No live `getMe`, live `getWebhookInfo`,
registered-bot link, or live document download was observed. This issue's live
acceptance is therefore **blocked**, not fabricated. The synthetic Docker
retrieval result is complete and remains explicitly labeled `live: false`.

## Acceptance mapping

| Acceptance | Evidence |
| --- | --- |
| Private token placeholder/runtime | `.env.example`, Compose secret, Django secret-file setting |
| Receiver and webhook preflight | Unit-tested `preflight_receiver` and live receiver lock |
| One active receiver | Atomic lock command in `telegram_live_validation.py` |
| Dedicated account/private link | Blocked: no live account, chat, or credentials |
| Synthetic PDF conversion and original request | Real Docker converter smoke plus simulated Telegram Proceed/delivery |
| Original bytes match delivered PDF | Synthetic SHA-256 and byte comparison passed |
| Live evidence separate | Live output schema is separate and live evidence remains pending |
