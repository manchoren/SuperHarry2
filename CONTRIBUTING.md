# Contributing to SuperHarry2

Start with [GitHub Issues](https://github.com/manchoren/SuperHarry2/issues).
Use an issue for a bug report, feature request, or specification. For a bug,
include the environment, steps to reproduce with synthetic data, and the
expected and actual behavior. Keep credentials, private conversations, and
uploaded files out of reports, screenshots, and commits.

## Choose the scope

Read the issue, comments, and blockers before starting. Check that all blockers
are closed. The [issue workflow](docs/agents/issue-tracker.md) explains how to
link parent issues and dependencies. See the [label guide](docs/agents/triage-labels.md)
for triage states.

Use the [glossary](GLOSSARY.md) for names in code, tests, and issues. Check the
[architecture](docs/architecture.md) for agreed decisions and the
[milestones](docs/milestones.md) for acceptance criteria. Consult the relevant
active `docs/*-spec.md` for unfinished behavior. Flag conflicts on the issue
before changing the acceptance criteria.

## Run a focused test

Use Python 3.13 to match [CI](.github/workflows/ci.yml). From the repository
root in a fresh PowerShell session, create a virtual environment and configure
Django for local tests. These commands need no provisioned gateway.

```powershell
py -3.13 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements-dev.txt
$env:DJANGO_SETTINGS_MODULE = "superharry.settings"
$env:DJANGO_SECRET_KEY = "local-synthetic-test-key"
$env:DJANGO_DATABASE_PATH = ":memory:"
& $python -m django test tests.test_account_management
```

Replace `tests.test_account_management` with the module, class, or test method
covering your change. For a bug fix, reproduce the failure in a regression
test and confirm it passes after the fix. For owner-scoped data, check that
another account cannot read or modify it.

## Check the change

Run the application checks in the same shell. Include migrations with model
changes. The dry run detects missing migrations without writing files.

```powershell
git diff --check HEAD
& $python -m ruff check --select F821,F822,F823 .
& $python -m django check
& $python -m django makemigrations --check --dry-run
& $python -m django test --verbosity 1
```

### Screens and shared components

Follow the [UI guide](docs/ui-contribution.md). Extend `ui/base.html` and reuse
[shared styles](superharry/static/superharry/components.css). For a new reusable
pattern, add a synthetic example and copyable markup to the
[catalog source](docs/ui-components/index.html), then regenerate the template.

```powershell
& $python scripts/sync_ui_catalog.py
& $python scripts/sync_ui_catalog.py --check
```

Review the generated diff. Exercise keyboard focus, narrow layouts, themes,
reduced motion, and accessibility. The `ui-components` job in
[CI](.github/workflows/ci.yml) lists the Playwright, Chromium, and axe-core
setup and smoke tests for each screen.

### Skills and isolation

Use Docker Desktop on Windows for local integration. Read the
[runtime policy](docs/runtime-policy.md) and check the active engine before
running a worker.

```powershell
docker version
& $python -c "from scripts.run_skill_jobs import validate_runtime; validate_runtime()"
```

If the policy check fails, report the runtime as blocked. With a supported
engine, follow the [runbook](docs/vm-runbook.md) and the `sandbox` job in
[CI](.github/workflows/ci.yml) for the worker build and relevant smoke tests.
Use isolated state and synthetic inputs. Verify the actual limits and cleanup
in Docker. A mock worker or bypassed runtime check cannot establish isolation.

## Documentation and specification updates

Review the [documentation map](README.md#documentation-map) for every
contribution. Update affected local specifications and documentation in the
same change as the implementation.

| If the change affects | Update |
| --- | --- |
| Approved requirements or unfinished behavior | The relevant active `docs/*-spec.md` |
| Architecture or security decisions | [Architecture](docs/architecture.md) |
| Agreed acceptance criteria | [Milestones](docs/milestones.md) |
| Domain terminology | [Glossary](GLOSSARY.md) |
| Deployment or configuration | [Runbook](docs/vm-runbook.md) |
| Reusable UI components | [UI catalog](docs/ui-components/index.html) and its generated template |

When a specification is fully implemented, move lasting decisions to their
canonical documents and remove the completed spec. If no documentation needs
to change, briefly explain why in your contribution summary.

## Share results

Link the issue in your change summary. Record the tested revision, commands,
and results for each acceptance criterion. Mark incomplete or blocked items
and explain what remains. Distinguish local tests, Docker integration, running
deployment checks, and live-provider results. Post the resolution on the issue
before closing it. Keep ticket evidence in the issue.
