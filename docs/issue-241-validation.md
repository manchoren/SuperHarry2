# Issue #241 reusable workspace Docker and chat validation

## Environment

- Local worktree: `C:\SuperHarry2-worktrees\issue-241`
- Branch: `copilot/issue-241-verify-reusable-workspace-through-docker-and-chat`
- Draft pull request: [#249](https://github.com/manchoren/SuperHarry2/pull/249)
- Parent specification: [#232](https://github.com/manchoren/SuperHarry2/issues/232)
- Docker Desktop: 4.100.1
- Docker Engine: 29.9.3
- runc: 1.5.3
- containerd: 2.4.2
- Docker Compose: v5.7.1

## Tested revision and commands

The first implementation revision was `5f7adb0`. The post-rebase and review-fix revision is recorded by the branch head that follows this document.

```powershell
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
python -m django test tests.test_workspace_sandbox tests.test_conversation_workspaces
python -m tests.workspace_sandbox_smoke
$browser=(python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()" | Select-Object -First 1)
$env:UI_BROWSER_PATH=$browser
python tests/workspace_browser_smoke.py
```

## Docker and browser outcomes

- Focused workspace unit and contract tests passed: 34 tests, 1 skipped.
- Post-rebase Docker smoke passed on bounded rerun: same container ID across three sequential calls, one start, no image pull or build.
- Browser smoke passed: attached synthetic input, intermediate script reuse, and downloadable `report.txt` versions.
- Downloaded bytes were verified as `readonly-source` and `readonly-source-revised`.
- Browser smoke observed cold/warm timings without benchmark enforcement:
  - Final cold: 2.387 seconds
  - Warm: 1.633 seconds and 1.665 seconds
- Docker smoke observed cold/warm timings without benchmark enforcement:
  - Cold: 2.697 seconds
  - Warm readonly: 1.614 seconds
  - Warm offline: 1.495 seconds

## Acceptance mapping

| Acceptance | Evidence |
| --- | --- |
| Attached-file read and intermediate-file reuse | Browser smoke reads `source.txt`, creates `report.py`, revises and reruns it. |
| Downloadable artifact with actual bytes | Chromium verifies both downloaded `report.txt` payloads. |
| Three sequential calls and container reuse | Docker and browser smokes assert same container ID and one started container. |
| No pull or build | Smoke checks the local image ID is unchanged; worker creation uses `--pull=never`. |
| Cold/warm timing diagnosis | Timings are reported but are not gates. |
| Idle expiry and restart recovery | Docker smoke expires and reconciles containers; browser smoke stops and replaces a committed workspace container. |
| Separate chats | Browser smoke creates a separate workspace and verifies a different container identity. |
| Deletion cleanup | Browser smoke uses the confirmed conversation deletion HTTP endpoint and verifies container removal. |
| Offline and read-only boundaries | Docker smoke rejects input writes and network access. |
| Resource limits and bounded output | Docker smoke checks CPU, memory, PID, transient storage, timeout, and bounded output. |
| Cancellation and timeout prevent commit | Focused Django and Docker smokes verify cancelled/time-out candidates do not commit. |
| Unconfirmed teardown | Docker smoke replaces the sandbox and prevents pending writes after unconfirmed removal. |
| Worker unavailability | Transport unit test and browser smoke verify `worker_unavailable` normalization. |

## Remaining environment boundary

No deployment or live-provider acceptance was performed. This is controlled Docker Desktop and synthetic-data evidence only.
