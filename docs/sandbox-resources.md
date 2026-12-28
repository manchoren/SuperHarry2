# Sandbox resources and file delivery

On Windows, the skill worker runs Docker and WSL commands for scratch disk management without opening console windows, including during periodic cleanup checks.

## Defaults

The administrator configures the Docker Desktop deployment in the project .env file. Process environment values take precedence. Use whole bytes or binary k, m and g suffixes for sizes.

| Setting | Default | Scope |
| --- | --- | --- |
| SANDBOX_MEMORY_LIMIT | 4g | Per sandbox container, with no additional swap |
| SANDBOX_CPU_LIMIT | 2 | CPU quota per sandbox container |
| SANDBOX_PIDS_LIMIT | 256 | Processes and threads per sandbox container |
| SANDBOX_DISK_LIMIT | 256g | Maximum logical size of each sparse scratch filesystem |
| SANDBOX_MIN_FREE_DISK | 20g | Reserve at disk admission on both Windows and the Docker data filesystem |
| SANDBOX_MAX_CONCURRENT | 1 | Active skill jobs and workspace commands sharing a Docker engine |
| SANDBOX_MAX_ARTIFACT_SIZE | 256m | Combined decoded output per skill run, with at most five files |

Apply the same settings to both trusted launchers. Keep the Docker engine memory budget large enough for concurrent jobs, idle workspace containers, Django and the other services. An active command holds a Docker name reservation that expires after ten minutes if the launcher crashes. Return a busy result when all slots are occupied.

## Storage lifecycle

On Windows with the Docker Desktop WSL backend, provision a sparse ext4 image on the Docker data disk for each disposable skill container at /work and each reusable conversation container at /tmp. A conversation container retains its private temporary disk across commands until removal. Keep the 64 MiB workspace candidate transfer budget, persistent account and conversation quotas, archive checks and operation-specific limits independent. The converter also keeps a 64 MiB memory-backed /tmp. The root filesystem stays read-only. Sandbox processes run without capabilities, Docker access, application secrets or direct network access.

Size each new disk to the lesser of the configured ceiling and the smaller free-space reading less the reserve, divided among configured slots. Round down to whole MiB and reject less than 32 MiB. Filesystem metadata uses part of the space. The reserve is an admission check. Other writers can change available space during execution. A Docker virtual disk can retain allocated host blocks after files are deleted.

The public download skill may retrieve one response of up to 100 MiB (104,857,600 bytes). The workspace transfer reserves a separate 100 MiB for the selected temporary file at `input/download`. Other candidate data retains its 64 MiB budget. Base64 framing is accounted for separately. Persistent file quotas and configured artifact limits still apply.

The trusted Windows worker provisions disks through WSL. The Compose workspace worker requests a random disk identifier through the dedicated workspace-scratch directory. Sandbox containers receive only their own mounted directory. Remove disposable disks after container cleanup and reclaim workspace disks once the corresponding container disappears. Preserve busy mounts on cleanup failure. On restart the broker reconciles workspace markers against Docker labels. An interrupted disposable job can leave an orphaned mount or image for operator inspection.

Use compose.skill.yaml with the continuous Windows worker. Rebuild the skill, browser, converter, workspace and application images together and restart the host worker after configuration changes. If Docker Desktop storage was moved, set SANDBOX_STORAGE_DRIVE to a Windows directory on its actual drive. Other skill hosts retain a bounded memory-backed fallback up to 1 GiB. Workspace deployments without the scratch queue retain the 16 MiB temporary filesystem.

## Delivery contract

Django, the launcher, worker and importer enforce the decoded byte budget. The legacy DJANGO_SKILL_OUTPUT_MAX_BYTES can lower the ceiling. Base64 transport includes separate framing space. Keep smaller operation-specific limits, including office conversion and browser screenshots. The input request limit remains 8 MiB. A large downloadable artifact may exceed the input budget for another operation.

Reject invalid output limits before execution with an explicit reason. Live web chat waits for terminal skill results and returns failures to the agent for bounded recovery under the [skill operations contract](skill-operations-spec.md). Allow correction of invalid arguments before dispatch. Require a non-partial delivery of the expected type for document creation and conversion. Keep read-only results and owner-scoped downloads available.

## Acceptance

- Generate hola_mundo.pdf with an 8 MiB request and with the default output budget. Extract and verify the text hola mundo from both results.
- Verify CPU, memory, process enforcement, read-only root, network isolation and cleanup. Demonstrate that a small disk accepts an in-budget write and rejects an excessive write.
- Verify concurrent admission, low-space rejection and reclamation after container removal.
- Verify that a failed PDF run cannot produce a model success follow-up. Reject missing deliveries and import valid results above the previous 2 MiB ceiling.

Run python -m tests.sandbox_limits_smoke and python -m tests.skill_sandbox_smoke on Windows Docker Desktop with freshly built worker images. Run the Django artifact, lifecycle, chat and workspace tests with an isolated database.
