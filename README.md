# SuperHarry2

SuperHarry2 is a Django chat application with a conversation sidebar, a message composer, and streaming replies. OmniRoute manages language models and providers. The current working environment is Docker Desktop on Windows. Users can request CSV summaries in chat through the isolated skill runtime.

## Documentation map

Keep each kind of project knowledge in one place:

| Source | Authority |
| --- | --- |
| [GLOSSARY.md](GLOSSARY.md) | Domain terms and vocabulary |
| [Architecture and agreed decisions](docs/architecture.md) | Current product, security, and system decisions |
| [Milestones and acceptance criteria](docs/milestones.md) | Current acceptance scope, test evidence, and remaining gates |
| [Docker and deployment runbook](docs/vm-runbook.md) | Operator procedures and validation commands |
| [Runtime policy](docs/runtime-policy.md) | Supported Docker runtime baseline |
| [UI contribution guide](docs/ui-contribution.md) and [screen catalog](docs/ui-components/index.html) | UI patterns and the canonical synthetic screen reference |
| Active files ending in `-spec.md` | Approved behavior for work that is not yet complete |
| GitHub Issues and commit history | Historical planning, implementation evidence, and closed-ticket discussion |
| Files under `superharry/skills/` | Runtime skill instructions, compatibility contracts, provenance, and licenses |

Do not copy a current decision into another document. Link to the canonical source. When a specification is implemented, move its durable rules to architecture, an operational document, or the UI catalog, then remove the specification. Do not check in issue-by-issue validation reports as long-term product documentation.

The Django recovery service can be started with Docker Compose using the [Docker and deployment runbook](docs/vm-runbook.md#start-the-django-recovery-service). The milestone document distinguishes current Docker checks from historical VM evidence and tracks remaining acceptance checks.

To provision Django and a private OmniRoute gateway, set the provider variables listed in [.env.example](.env.example) in a local `.env` file and run `python scripts/provision.py`. See [Provision](docs/vm-runbook.md#provision) for deployment options.

For an existing provisioned installation, run `python scripts/deploy.py` to deploy the current checkout, or `python scripts/deploy.py --watch` to redeploy after application changes.

In Django admin, the recovery superuser can create users and delegate regular account management. To delegate, enable `Staff status` on the user and add them to the `Administrators` group. Group membership and privilege grants are managed by the superuser.

## Development checks

Install the pinned development dependencies and run the same undefined-name check as CI. On Windows PowerShell:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m ruff check --select F821,F822,F823 .
```

On Linux:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m ruff check --select F821,F822,F823 .
```

After editing the screen catalog, run `python scripts/sync_ui_catalog.py`. Use `python scripts/sync_ui_catalog.py --check` to reject catalog drift.
