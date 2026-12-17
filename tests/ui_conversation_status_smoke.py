"""Exercise live conversation indicators with a real browser and isolated data."""
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from wsgiref.simple_server import make_server

from playwright.sync_api import expect, sync_playwright

with tempfile.TemporaryDirectory(prefix="superharry-status-") as directory:
    os.environ.update(DJANGO_SETTINGS_MODULE="superharry.settings", DJANGO_SECRET_KEY="synthetic-test", DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"))
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections
    from django.utils import timezone
    from superharry.models import ChatSubmission, Conversation, Message, TelegramChatLink

    call_command("migrate", verbosity=0)
    user = get_user_model().objects.create_user(username="status-user", password="synthetic-password-32")
    target = Conversation.objects.create(owner=user, title="Target chat")
    reply = Message.objects.create(conversation=target, role="assistant", complete=False, in_progress=True)
    submission = ChatSubmission.objects.create(owner=user, reply=reply, fingerprint="active-target")
    older_chats = [
        Conversation.objects.create(
            owner=user,
            title=f"Opened {days} days ago",
            last_opened_at=timezone.now() - timedelta(days=days, hours=1),
        )
        for days in (1, 2)
    ]
    for days, chat in enumerate(older_chats, start=1):
        Message.objects.create(conversation=chat, role="user", created_at=timezone.now() - timedelta(days=days))
    link = TelegramChatLink.objects.create(
        account=user, telegram_user_id=42, private_chat_id=42, active_conversation=target,
    )
    server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))

    def serve():
        try:
            server.serve_forever()
        finally:
            connections.close_all()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def database(operation):
        def execute():
            try:
                return operation()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(execute).result()

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ["UI_BROWSER_PATH"], headless=True)
            context = browser.new_context()
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/login/")
            page.get_by_label("Username:").fill("status-user")
            page.get_by_label("Password:").fill("synthetic-password-32")
            page.get_by_role("button", name="Sign in").click()
            expect(page.locator("#composer").get_by_role("button", name="Send", exact=True)).to_be_visible()
            today = page.locator('.conversation-group[data-group="today"]')
            yesterday = page.locator('.conversation-group[data-group="yesterday"]')
            older = page.locator('.conversation-group[data-group="older"]')
            assert today.evaluate("(group) => group.open")
            assert not yesterday.evaluate("(group) => group.open")
            assert not older.evaluate("(group) => group.open")
            expect(today.get_by_role("img", name="Telegram")).to_be_visible()
            yesterday.locator("summary").focus()
            yesterday.locator("summary").press("Enter")
            expect(yesterday.get_by_role("link", name="Opened 1 days ago", exact=False)).to_be_visible()
            active_chat = context.new_page()
            active_chat.goto(f"http://127.0.0.1:{server.server_port}/chat/{target.pk}/")
            expect(active_chat.locator("#composer").get_by_role("button", name="Cancel", exact=True)).to_be_visible()
            active_chat.close()
            database(lambda: ChatSubmission.objects.filter(pk=submission.pk).update(active=False))
            label = page.locator(f'[data-conversation-id="{target.pk}"]')
            page.get_by_text("Thinking…").wait_for()
            database(lambda: Message.objects.filter(pk=reply.pk).update(complete=True, in_progress=False, completed_at=timezone.now()))
            page.get_by_text("New response").wait_for(timeout=10000)
            today.get_by_role("link", name="Target chat", exact=False).click()
            page.get_by_text("Seen just now").wait_for()
            completed = timezone.now()
            database(lambda: Message.objects.create(conversation_id=target.pk, role="assistant", complete=True, completed_at=completed))
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                seen = database(lambda: Conversation.objects.values_list("seen_through", flat=True).get(pk=target.pk))
                if seen >= completed:
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("Visible conversation was not marked seen")
            assert "Seen" in label.inner_text()
            page.locator("[data-interface-language] summary").click()
            page.locator('[data-interface-language-choice="es-419"]').click()
            page.wait_for_function("document.documentElement.lang === 'es-419'")
            for chat, expected in zip(older_chats, ("Visto hace 1 día", "Visto hace 2 días")):
                seen_label = page.locator(f'[data-conversation-id="{chat.pk}"]')
                expect(seen_label).to_have_text(f"✓ {expected}")
            page.goto(f"http://127.0.0.1:{server.server_port}/chat/{older_chats[1].pk}/")
            assert older.evaluate("(group) => group.open")
            assert not yesterday.evaluate("(group) => group.open")
            active_row = page.locator(f'[data-row-conversation-id="{older_chats[1].pk}"]')
            expect(active_row.get_by_role("link")).to_have_attribute("aria-current", "page")
            today.locator("summary").click()
            assert not today.evaluate("(group) => group.open")
            database(lambda: TelegramChatLink.objects.filter(pk=link.pk).update(active_conversation=older_chats[1]))
            database(lambda: Message.objects.create(conversation=older_chats[1], role="user"))
            expect(today.locator(f'[data-row-conversation-id="{older_chats[1].pk}"]')).to_be_visible(timeout=10000)
            expect(active_row.get_by_role("img", name="Telegram")).to_be_visible()
            expect(today.get_by_role("img", name="Telegram")).to_have_count(1)
            page.emulate_media(color_scheme="dark", reduced_motion="reduce")
            page.set_viewport_size({"width": 390, "height": 844})
            toggle = page.locator(".menu-toggle")
            expect(toggle).to_have_attribute("aria-expanded", "false")
            toggle.click()
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            expect(active_row.get_by_role("img", name="Telegram")).to_be_visible()
            page.keyboard.press("Escape")
            expect(toggle).to_be_focused()
            browser.close()
        print("Conversation status browser smoke passed")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        connections.close_all()
