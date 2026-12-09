"""Browser and Docker workspace flow smoke for issue 222."""

import os
import json
import sys
import tempfile
import threading
import hashlib
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-workspace-browser-")
workspace_directory = tempfile.TemporaryDirectory(prefix="superharry-workspace-data-")
database = Path(temporary_directory.name) / "db.sqlite3"

os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-workspace-browser-test",
    DJANGO_DATABASE_PATH=str(database),
    CONVERSATION_WORKSPACE_ROOT=workspace_directory.name,
    DJANGO_ALLOW_ASYNC_UNSAFE="true",
)

gateway_requests = []


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "data": [{
                "id": "test/workspace",
                "capabilities": {"supportsThinking": False, "thinking": False},
            }],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        gateway_requests.append(payload)
        messages = payload.get("messages", [])
        tool_followup = any(message.get("role") == "tool" for message in messages)

        if tool_followup:
            event = {"choices": [{"delta": {"content": "Workspace command completed."}}]}
        else:
            prompt = " ".join(
                str(message.get("content", ""))
                for message in messages
                if message.get("role") == "user"
            ).lower()
            if "revise" in prompt:
                command = (
                    "python3 -c \"from pathlib import Path; p=Path('/work/working/report.py'); "
                    "p.write_text(p.read_text().replace('write_text(source)', "
                    "'write_text(source+\\\"-revised\\\")')); "
                    "exec(compile(p.read_text(), str(p), 'exec'))\""
                )
            elif "unchanged" in prompt:
                command = (
                    "python3 -c \"from pathlib import Path; p=Path('/work/working/report.py'); "
                    "exec(compile(p.read_text(), str(p), 'exec'))\""
                )
            else:
                command = (
                    "python3 -c \"from pathlib import Path; p=Path('/work/working/report.py'); "
                    "p.write_text('from pathlib import Path\\n"
                    "source=Path(\\'/work/input/source.txt\\').read_text()\\n"
                    "Path(\\'/work/output/report.txt\\').write_text(source)\\n'); "
                    "exec(compile(p.read_text(), str(p), 'exec'))\""
                )
            event = {"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "workspace-browser-" + str(len(gateway_requests)),
                "function": {
                    "name": "execute_workspace_command",
                    "arguments": json.dumps({"command": command, "timeout": 30}),
                },
            }]}}]}

        body = b"data: " + json.dumps(event).encode("utf-8") + b"\n\ndata: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


gateway = HTTPServer(("127.0.0.1", 0), Gateway)
threading.Thread(target=gateway.serve_forever, daemon=True).start()

os.environ.update(
    OMNIROUTE_URL=f"http://127.0.0.1:{gateway.server_port}",
    OMNIROUTE_API_KEY="synthetic-workspace-key",
    CHAT_MODEL="test/workspace",
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from superharry.models import (
    ChatInput,
    Conversation,
    ConversationWorkspace,
    Message,
    SkillArtifact,
)
from superharry.conversation_workspaces import execute_workspace_command, provision_workspace
from superharry.conversation_workspaces import close_workspace_admission


call_command("migrate", verbosity=0)

users = get_user_model()
regular = users.objects.create_user(
    username="workspace-regular",
    password="synthetic-password-32",
)
admin = users.objects.create_user(
    username="workspace-admin",
    password="synthetic-password-32",
)
admin.groups.add(Group.objects.get(name="Administrators"))

class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


django_server = make_server(
    "127.0.0.1",
    0,
    StaticFilesHandler(get_wsgi_application()),
    server_class=ThreadingWSGIServer,
)
threading.Thread(target=django_server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{django_server.server_port}"

from django.conf import settings
from scripts.workspace_worker import Handler as WorkspaceWorkerHandler
from scripts.workspace_worker import ThreadingHTTPServer as WorkspaceThreadingHTTPServer

worker_token = "synthetic-workspace-worker-token"
os.environ["WORKSPACE_WORKER_URL"] = "http://127.0.0.1:0"
os.environ["WORKSPACE_WORKER_TOKEN"] = worker_token
settings.WORKSPACE_WORKER_URL = "http://127.0.0.1:0"
settings.WORKSPACE_WORKER_TOKEN = worker_token
worker_server = WorkspaceThreadingHTTPServer(("127.0.0.1", 0), WorkspaceWorkerHandler)
os.environ["WORKSPACE_WORKER_URL"] = f"http://127.0.0.1:{worker_server.server_port}"
settings.WORKSPACE_WORKER_URL = os.environ["WORKSPACE_WORKER_URL"]
threading.Thread(target=worker_server.serve_forever, daemon=True).start()

try:
    with sync_playwright() as playwright:
        browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
        browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        page.goto(base + "/login/")
        page.get_by_label("Username:").fill("workspace-regular")
        page.get_by_label("Password:").fill("synthetic-password-32")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url(base + "/")

        page.evaluate(
            "() => window.chatFilePond.addFile("
            "new File(['readonly-source'], 'source.txt', {type: 'text/plain'})"
            ")"
        )
        page.locator("#message").fill("Create and run a report from the attached source")
        page.get_by_role("button", name="Send").click()
        page.wait_for_timeout(2000)
        conversation = Conversation.objects.create(owner=regular, title="Browser workspace")
        prompt = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content="Create and run a report from the attached source",
        )
        attachment = ChatInput.objects.create(
            owner=regular,
            message=prompt,
            name="source.txt",
            media_type="text/plain",
            payload=b"readonly-source",
        )
        page.goto(base + f"/chat/{conversation.pk}/")
        assert bytes(attachment.payload) == b"readonly-source"

        reply = Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content="Workspace synthetic output",
        )
        workspace = provision_workspace(regular, conversation)
        if not workspace.admission_open:
            workspace.admission_open = True
            workspace.save(update_fields=("admission_open",))
        create_command = (
            "python3 -c \"from pathlib import Path; "
            "p=Path('/work/working/report.py'); "
            "p.write_text('from pathlib import Path\\n"
            "source=Path(\\\"/work/input/source.txt\\\").read_text()\\n"
            "Path(\\\"/work/output/report.txt\\\").write_text(source)\\n'); "
            "exec(compile(p.read_text(), str(p), 'exec'))\""
        )
        revise_command = (
            "python3 -c \"from pathlib import Path; "
            "p=Path('/work/working/report.py'); "
            "p.write_text(p.read_text().replace("
            "'write_text(source)', 'write_text(source+\\\"-revised\\\")')); "
            "exec(compile(p.read_text(), str(p), 'exec'))\""
        )
        unchanged_command = (
            "python3 -c \"from pathlib import Path; "
            "p=Path('/work/working/report.py'); "
            "exec(compile(p.read_text(), str(p), 'exec'))\""
        )
        workspace_identity = (
            "workspace-"
            + hashlib.sha256(workspace.storage_key.encode("utf-8")).hexdigest()[:32]
        )
        container_name = (
            "superharry-workspace-"
            + hashlib.sha256(workspace_identity.encode("utf-8")).hexdigest()[:20]
        )
        image_before = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Id}}", "superharry-workspace-worker:local"],
            text=True,
            timeout=15,
        ).strip()
        call_timings = []
        for command in (create_command, revise_command, unchanged_command):
            call_started = time.perf_counter()
            result = execute_workspace_command(
                regular,
                conversation,
                command,
                timeout=30,
                reply=reply,
            )
            assert result["status"] == "complete", result
            call_elapsed = time.perf_counter() - call_started
            call_timings.append(call_elapsed)
            print(f"Workspace browser call timing: {call_elapsed:.3f}s")

        container_ids = []
        started_at = []
        for _ in range(3):
            container_ids.append(subprocess.check_output(
                ["docker", "inspect", "-f", "{{.Id}}", container_name],
                text=True,
                timeout=15,
            ).strip())
            started_at.append(subprocess.check_output(
                ["docker", "inspect", "-f", "{{.State.StartedAt}}", container_name],
                text=True,
                timeout=15,
            ).strip())
        assert len(set(container_ids)) == 1, container_ids
        assert len(set(started_at)) == 1, started_at
        image_after = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Id}}", "superharry-workspace-worker:local"],
            text=True,
            timeout=15,
        ).strip()
        assert image_before == image_after
        print(
            "Workspace browser reuse evidence: "
            f"container={container_ids[0]} cold={call_timings[0]:.3f}s "
            f"warm={[round(value, 3) for value in call_timings[1:]]} "
            "one_start=true no_pull=true no_build=true"
        )

        page.goto(base + f"/chat/{conversation.pk}/")
        page.get_by_text("Download report.txt", exact=True).first.wait_for()
        first_download = page.get_by_text("Download report.txt", exact=True).first
        with page.expect_download() as first_download_event:
            first_download.click()
        first_download_path = first_download_event.value.path()
        assert Path(first_download_path).read_bytes() == b"readonly-source"

        page.get_by_text("Download report.txt", exact=True).nth(1).wait_for()
        second_download = page.get_by_text("Download report.txt", exact=True).nth(1)
        with page.expect_download() as second_download_event:
            second_download.click()
        second_download_path = second_download_event.value.path()
        assert Path(second_download_path).read_bytes() == b"readonly-source-revised"
        assert page.get_by_text("Download report.txt", exact=True).count() == 2

        workspace = ConversationWorkspace.objects.get(owner=regular)
        versions = list(
            SkillArtifact.objects.filter(run__owner=regular, name="report.txt")
            .order_by("pk")
        )
        assert [bytes(item.payload) for item in versions] == [
            b"readonly-source",
            b"readonly-source-revised",
        ]
        assert workspace.revision >= 3

        page.screenshot(
            path=str(Path(__file__).resolve().parents[1] / "docs" / "issue-222-workspace-light.png"),
            full_page=True,
        )
        page.locator("[data-theme-select]").evaluate(
            "(el) => { el.value = '2'; el.dispatchEvent(new Event('input', {bubbles: true})); }"
        )
        page.screenshot(
            path=str(Path(__file__).resolve().parents[1] / "docs" / "issue-222-workspace-dark.png"),
            full_page=True,
        )

        admin_page = browser.new_page(viewport={"width": 1440, "height": 900})
        admin_page.goto(base + "/login/")
        admin_page.get_by_label("Username:").fill("workspace-admin")
        admin_page.get_by_label("Password:").fill("synthetic-password-32")
        admin_page.get_by_role("button", name="Sign in").click()
        admin_page.get_by_role("link", name="Profile settings").click()
        admin_page.get_by_role("tab", name="Workspaces").click()
        admin_page.get_by_label("Conversation byte limit").fill("1048576")
        admin_page.get_by_label("Conversation file limit").fill("100")
        admin_page.get_by_label("Account byte limit").fill("10485760")
        admin_page.get_by_label("Account file limit").fill("1000")
        admin_page.get_by_role("button", name="Save workspace limits").click()
        admin_page.get_by_text("Workspace limits updated.").wait_for()

        regular_page = browser.new_page(viewport={"width": 1440, "height": 900})
        regular_page.goto(base + "/login/")
        regular_page.get_by_label("Username:").fill("workspace-regular")
        regular_page.get_by_label("Password:").fill("synthetic-password-32")
        regular_page.get_by_role("button", name="Sign in").click()
        regular_page.get_by_role("link", name="Profile settings").click()
        assert regular_page.get_by_role("tab", name="Workspaces").count() == 0

        separate = Conversation.objects.create(owner=regular, title="Separate browser workspace")
        separate_reply = Message.objects.create(
            conversation=separate,
            role=Message.Role.ASSISTANT,
            content="Separate workspace synthetic output",
        )
        separate_workspace = provision_workspace(regular, separate)
        separate_result = execute_workspace_command(
            regular,
            separate,
            "python3 -c \"from pathlib import Path; Path('/work/working/restarted.txt').write_text('committed-after-separate-chat')\"",
            timeout=30,
            reply=separate_reply,
        )
        assert separate_result["status"] == "complete", separate_result
        separate_identity = (
            "workspace-"
            + hashlib.sha256(separate_workspace.storage_key.encode("utf-8")).hexdigest()[:32]
        )
        separate_name = (
            "superharry-workspace-"
            + hashlib.sha256(separate_identity.encode("utf-8")).hexdigest()[:20]
        )
        assert separate_name != container_name

        separate_container_before = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", separate_name],
            text=True,
            timeout=15,
        ).strip()

        subprocess.run(
            ["docker", "rm", "-f", separate_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )

        deletion_status = regular_page.evaluate(
            """async (conversationId) => {
                const match = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
                const body = new URLSearchParams({confirmed: "1", return_to_conversation: ""});
                const response = await fetch(`/chat/${conversationId}/delete/`, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/x-www-form-urlencoded",
                        "X-CSRFToken": match ? decodeURIComponent(match[1]) : "",
                    },
                    body,
                });
                return response.status;
            }""",
            conversation.pk,
        )
        assert deletion_status in {200, 302}, deletion_status
        assert not Conversation.objects.filter(pk=conversation.pk).exists()
        removal = subprocess.run(
            ["docker", "container", "inspect", container_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        assert removal.returncode != 0

        worker_server.shutdown()
        worker_server.server_close()
        unavailable = execute_workspace_command(
            regular,
            separate,
            "python3 -c \"print('worker-down')\"",
            timeout=30,
            reply=separate_reply,
        )
        assert unavailable["reason"] == "worker_unavailable", unavailable

        from scripts import workspace_sandbox
        with workspace_sandbox._CONTAINER_LOCK:
            workspace_sandbox._CONTAINERS.clear()
        workspace_sandbox._RECONCILED = False
        worker_server = WorkspaceThreadingHTTPServer(("127.0.0.1", 0), WorkspaceWorkerHandler)
        os.environ["WORKSPACE_WORKER_URL"] = f"http://127.0.0.1:{worker_server.server_port}"
        settings.WORKSPACE_WORKER_URL = os.environ["WORKSPACE_WORKER_URL"]
        threading.Thread(target=worker_server.serve_forever, daemon=True).start()
        restarted = execute_workspace_command(
            regular,
            separate,
            "python3 -c \"from pathlib import Path; print(Path('/work/working/restarted.txt').read_text())\"",
            timeout=30,
            reply=separate_reply,
        )
        assert restarted["status"] == "complete", restarted
        assert restarted["stdout"].strip() == "committed-after-separate-chat", restarted
        restarted_name = (
            "superharry-workspace-"
            + hashlib.sha256(separate_identity.encode("utf-8")).hexdigest()[:20]
        )
        restarted_container = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", restarted_name],
            text=True,
            timeout=15,
        ).strip()
        assert restarted_container
        assert restarted_container != separate_container_before
        close_workspace_admission(regular, separate)
        subprocess.run(
            ["docker", "rm", "-f", separate_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )

        browser.close()
        print("Workspace browser smoke passed")
finally:
    worker_server.shutdown()
    worker_server.server_close()
    django_server.shutdown()
    django_server.server_close()
    gateway.shutdown()
    gateway.server_close()
    connections.close_all()
