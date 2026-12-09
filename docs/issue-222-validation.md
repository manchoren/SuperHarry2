# Issue #222 workspace flow validation

## Environment

- Local checkout: `C:\SuperHarry2-worktrees\issue-222`
- Branch: `copilot/issue-222-verify-workspace-flow`
- Tested revision: `3ec864cb1e9a01b17dfd48f93dc6cf4e2c68839e`
- Docker Desktop: 4.100.1
- Docker Engine: 29.9.3
- runc: 1.5.3
- containerd: 2.4.2
- Docker Compose: v5.7.1
- Compose deployment: `superharry2-django-1`, `superharry2-scheduler-1`, `superharry2-omniroute-1`

## Docker and local evidence

The runtime policy passed:

```text
python -c "from scripts.run_skill_jobs import validate_runtime; validate_runtime(); print('Runtime policy passed')"
Runtime policy passed
```

Focused workspace integration tests passed:

```text
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
python -m django test tests.test_conversation_workspaces tests.test_model_settings
Ran 28 tests in 11.690s
OK
```

The disposable Docker workspace smoke passed:

```text
python -m tests.workspace_sandbox_smoke
Workspace sandbox smoke passed.
```

The browser smoke passed in Chromium and exercised the normal attachment/composer path, Docker-backed create/revise/unchanged runs, two downloadable versions, unchanged-output deduplication, authorized workspace settings, and regular-user denial:

```text
$browser=(python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()" | Select-Object -First 1)
$env:UI_BROWSER_PATH=$browser
python tests/workspace_browser_smoke.py
Workspace browser smoke passed
```

Normal-chat later-turn reuse passed in the focused Django seam:

```text
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
python -m django test tests.test_chat.ChatTests.test_workspace_commands_run_sequentially_and_reuse_the_workspace_in_later_turn
Ran 1 test in 3.737s
OK
```

Browser evidence:

- [Issue 222 workspace light screenshot](issue-222-workspace-light.png)
- [Issue 222 workspace dark screenshot](issue-222-workspace-dark.png)

## Persistence and restart evidence

The workspace sandbox smoke creates disposable containers and reruns commands after the candidate has been committed; the remaining-container assertion passed.

The Django recovery service was restarted and recovered HTTP availability:

```text
docker restart superharry2-django-1
Django restart health: HTTP 200
superharry2-django-1 Up 3 seconds
```

The scheduler and Django containers were restarted together and remained reachable:

```text
docker restart superharry2-scheduler-1
docker restart superharry2-django-1
scheduler/Django HTTP 200
superharry2-scheduler-1 Up 7 seconds
superharry2-django-1 Up 5 seconds
python -m tests.workspace_sandbox_smoke
Workspace sandbox smoke passed.
```

## Deployment evidence

No deployment or live-provider acceptance was performed. The Docker evidence is a controlled synthetic local/Docker Desktop check, not deployment or production evidence.

## Acceptance mapping

| Acceptance | Evidence |
| --- | --- |
| Attach a synthetic input through normal chat | Chromium FilePond attachment and ChatInput byte assertion passed |
| Create and run a script | Docker workspace create command passed |
| Inspect and download output | Chromium downloaded and verified `readonly-source` bytes |
| Revise in a later turn from a fresh container | Docker revision command ran with a new workspace container and persisted the committed script |
| Verify both downloadable versions | Chromium downloaded and verified original and revised bytes |
| Unchanged output adds no delivery | Docker rerun left exactly two `report.txt` artifacts |
| Authorized settings changes work | Chromium Administrator saved all four workspace limits |
| Regular-user denial holds | Chromium regular user had no Workspaces settings tab |
| Docker Desktop and browser evidence | Runtime policy, Docker smoke, Chromium smoke, screenshots |
| Persistence across worker restart | Disposable containers were recreated against committed candidate storage; Django container restart returned HTTP 200 |

## Separate result

The broad local Django test invocation ran 207 tests and reported 9 failures and 1 error in unrelated chat/settings areas:

```text
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
python -m django test tests.test_conversation_workspaces tests.test_chat tests.test_model_settings
```

The focused workspace and model-settings slice passed 28 tests. The broad failures are recorded here rather than presented as issue 222 acceptance.
