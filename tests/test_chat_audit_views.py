from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.utils import timezone
from unittest.mock import patch

from superharry.chat_audit import record
from superharry.models import ChatAuditAccess, ChatProcessingAudit


class ChatAuditAdministrationTests(TestCase):
    def setUp(self):
        self.regular = get_user_model().objects.create_user(username="audit-regular")
        self.admin = get_user_model().objects.create_user(
            username="audit-admin", is_staff=True
        )
        group, _ = Group.objects.get_or_create(name="Administrators")
        self.admin.groups.add(group)
        self.superuser = get_user_model().objects.create_superuser(username="audit-root")
        self.superuser_own_audit = record(
            owner=self.superuser,
            stage="finalization",
            outcome="success",
        )
        self.regular_audit = record(
            owner=self.regular,
            stage="finalization",
            outcome="success",
            selected_model="test/model",
        )
        self.privileged_audit = record(
            owner=self.admin,
            stage="finalization",
            outcome="success",
        )
        self.admin_own_audit = record(
            owner=self.admin,
            stage="finalization",
            outcome="success",
        )
        self.other_admin = get_user_model().objects.create_user(
            username="other-audit-admin", is_staff=True
        )
        self.other_admin.groups.add(group)
        self.other_privileged_audit = record(
            owner=self.other_admin,
            stage="finalization",
            outcome="success",
        )

    def test_regular_user_cannot_access_list_or_detail(self):
        client = Client()
        client.force_login(self.regular)
        self.assertEqual(client.get("/chat/audit/").status_code, 403)
        self.assertEqual(
            client.get(f"/chat/audit/{self.regular_audit.diagnostic_id}/").status_code,
            403,
        )

    def test_delegated_admin_sees_regular_owner_only_and_denied_detail_is_not_logged(self):
        client = Client()
        client.force_login(self.admin)
        listing = client.get("/chat/audit/")
        self.assertContains(listing, str(self.regular_audit.diagnostic_id))
        self.assertContains(listing, str(self.admin_own_audit.diagnostic_id))
        self.assertNotContains(listing, str(self.other_privileged_audit.diagnostic_id))
        self.assertEqual(
            client.get(f"/chat/audit/{self.other_privileged_audit.diagnostic_id}/").status_code,
            404,
        )
        self.assertEqual(ChatAuditAccess.objects.count(), 0)
        own_detail = client.get(
            f"/chat/audit/{self.admin_own_audit.diagnostic_id}/"
        )
        self.assertEqual(own_detail.status_code, 200)
        self.assertEqual(ChatAuditAccess.objects.count(), 1)

    def test_successful_detail_view_is_recorded_and_only_superuser_sees_access_events(self):
        client = Client()
        client.force_login(self.admin)
        detail = client.get(f"/chat/audit/{self.regular_audit.diagnostic_id}/")
        self.assertContains(detail, "Sanitized processing metadata only")
        self.assertEqual(ChatAuditAccess.objects.count(), 1)
        self.assertNotContains(detail, "Administrator detail views")
        client.force_login(self.superuser)
        root_detail = client.get(f"/chat/audit/{self.regular_audit.diagnostic_id}/")
        self.assertContains(root_detail, "Administrator detail views")
        self.assertContains(root_detail, "audit-admin")

    def test_delegated_admin_can_find_only_authorized_records_by_exact_diagnostic_id(self):
        earlier = self.admin_own_audit
        earlier.created_at = timezone.now() - timedelta(days=2)
        earlier.save(update_fields=("created_at",))

        self.client.force_login(self.admin)
        filters = {"owner": "", "from": "", "to": ""}
        own_id = str(earlier.diagnostic_id)
        own_search = self.client.get(
            "/chat/audit/", {**filters, "diagnostic_id": own_id}
        )
        self.assertEqual(list(own_search.context["records"]), [earlier])
        self.assertEqual(self.client.get(f"/chat/audit/{own_id}/").status_code, 200)

        forbidden_id = str(self.other_privileged_audit.diagnostic_id)
        forbidden_search = self.client.get(
            "/chat/audit/", {**filters, "diagnostic_id": forbidden_id}
        )
        self.assertEqual(list(forbidden_search.context["records"]), [])
        self.assertEqual(self.client.get(f"/chat/audit/{forbidden_id}/").status_code, 404)

    def test_filters_and_pagination_keep_filter_values(self):
        for index in range(30):
            record(
                owner=self.regular,
                stage="finalization",
                outcome="success",
                selected_model="test/model",
            )
        client = Client()
        client.force_login(self.superuser)
        response = client.get("/chat/audit/", {"model": "test/model"})
        self.assertContains(response, "page=2")
        self.assertContains(response, "model=test%2Fmodel")
        empty = client.get("/chat/audit/", {"diagnostic_id": "not-a-uuid"})
        self.assertContains(empty, "No Chat audit records match these filters")
        self.assertContains(empty, 'name="diagnostic_id"')

    def test_role_menu_defaults_use_today_and_initial_owner_scope(self):
        older = record(owner=self.regular, stage="finalization", outcome="success")
        older.created_at = timezone.now() - timedelta(days=2)
        older.save(update_fields=("created_at",))

        client = Client()
        client.force_login(self.admin)
        delegated = client.get("/chat/audit/")
        self.assertContains(delegated, str(self.regular_audit.diagnostic_id))
        self.assertContains(delegated, str(self.admin_own_audit.diagnostic_id))
        self.assertNotContains(delegated, str(older.diagnostic_id))
        self.assertNotContains(delegated, str(self.other_privileged_audit.diagnostic_id))

        client.force_login(self.superuser)
        superuser = client.get("/chat/audit/")
        self.assertContains(superuser, str(self.superuser_own_audit.diagnostic_id))
        self.assertNotContains(superuser, str(self.privileged_audit.diagnostic_id))
        self.assertNotContains(superuser, str(self.regular_audit.diagnostic_id))

    def test_clearing_both_dates_finds_retained_old_record(self):
        old = record(owner=self.regular, stage="finalization", outcome="success")
        old.created_at = timezone.now() - timedelta(days=5)
        old.save(update_fields=("created_at",))
        client = Client()
        client.force_login(self.superuser)
        response = client.get(
            "/chat/audit/",
            {"owner": "", "from": "", "to": "", "diagnostic_id": ""},
        )
        self.assertContains(response, str(old.diagnostic_id))

    def test_exact_diagnostic_id_combines_with_every_populated_filter(self):
        exact = record(
            owner=self.regular,
            stage="finalization",
            outcome="success",
            selected_model="target/model",
            selected_skill="target-skill",
        )
        conflicting = record(
            owner=self.regular,
            stage="finalization",
            outcome="gateway_failure",
            error_code="gateway_failure",
            selected_model="target/model",
            selected_skill="target-skill",
        )
        client = Client()
        client.force_login(self.superuser)
        response = client.get(
            "/chat/audit/",
            {
                "owner": "",
                "from": "",
                "to": "",
                "outcome": "gateway_failure",
                "model": "target/model",
                "skill": "target-skill",
                "diagnostic_id": str(exact.diagnostic_id),
            },
        )
        self.assertContains(
            response,
            "No Chat audit records match these filters",
        )
        matching = client.get(
            "/chat/audit/",
            {
                "owner": "",
                "from": "",
                "to": "",
                "outcome": "success",
                "model": "target/model",
                "skill": "target-skill",
                "diagnostic_id": str(exact.diagnostic_id),
            },
        )
        self.assertContains(matching, str(exact.diagnostic_id))
        self.assertNotContains(matching, str(conflicting.diagnostic_id))

    def test_results_are_newest_first_and_blank_filters_survive_pagination(self):
        older = record(owner=self.regular, stage="finalization", outcome="success")
        newer = record(owner=self.regular, stage="finalization", outcome="success")
        older.created_at = timezone.now() - timedelta(days=1)
        newer.created_at = timezone.now()
        older.save(update_fields=("created_at",))
        newer.save(update_fields=("created_at",))
        for index in range(24):
            record(owner=self.regular, stage="finalization", outcome="success")
        client = Client()
        client.force_login(self.superuser)
        response = client.get(
            "/chat/audit/",
            {"owner": "", "from": "", "to": "", "diagnostic_id": ""},
        )
        links = list(response.context["records"])
        timestamps = [record.created_at for record in links]
        self.assertEqual(timestamps, sorted(timestamps, reverse=True))
        paged = client.get(
            "/chat/audit/",
            {"owner": "", "from": "", "to": "", "diagnostic_id": "", "page": "2"},
        )
        self.assertContains(paged, "owner=")
        self.assertContains(paged, "from=")
        self.assertContains(paged, "to=")

    def test_expired_records_are_hidden_and_cleanup_is_bounded_idempotent(self):
        old = record(
            owner=self.regular,
            stage="finalization",
            outcome="success",
        )
        old.created_at = timezone.now() - timedelta(days=31)
        old.save(update_fields=("created_at",))
        old_access = ChatAuditAccess.objects.create(
            viewer=self.admin,
            viewer_id_snapshot=self.admin.pk,
            viewer_username=self.admin.username,
            target_owner_id_snapshot=self.regular.pk,
            target_owner_username=self.regular.username,
            audit_record_id=old.pk,
        )
        old_access.occurred_at = timezone.now() - timedelta(days=31)
        old_access.save(update_fields=("occurred_at",))
        client = Client()
        client.force_login(self.superuser)
        self.assertEqual(client.get(f"/chat/audit/{old.diagnostic_id}/").status_code, 404)
        with self.assertRaises(ValueError):
            from superharry.chat_audit import purge_expired

            purge_expired(batch_size=0)
        call_command("purge_chat_audit", batch_size=1)
        self.assertFalse(ChatProcessingAudit.objects.filter(pk=old.pk).exists())
        self.assertFalse(ChatAuditAccess.objects.filter(pk=old_access.pk).exists())
        call_command("purge_chat_audit", batch_size=1)
        self.assertTrue(ChatProcessingAudit.objects.filter(pk=self.regular_audit.pk).exists())

    def test_scheduled_cleanup_runs_and_reports_removed_records(self):
        from io import StringIO

        output = StringIO()
        with patch(
            "superharry.management.commands.run_schedules.purge_expired",
            return_value=3,
        ) as cleanup:
            call_command("run_schedules", stdout=output)
        cleanup.assert_called_once_with()
        self.assertIn("Removed 3 expired Chat audit records.", output.getvalue())

    def test_restart_recovery_terminalizes_audit_without_submission(self):
        orphaned = record(
            owner=self.regular,
            stage="admission",
            outcome="success",
        )
        self.assertEqual(orphaned.state, ChatProcessingAudit.State.PROCESSING)
        call_command("recover_chat_attempts")
        orphaned.refresh_from_db()
        self.assertEqual(orphaned.state, ChatProcessingAudit.State.TERMINAL)
        self.assertEqual(orphaned.outcome, ChatProcessingAudit.Outcome.INTERRUPTED)
        self.assertEqual(orphaned.error_code, "interrupted")

    def test_manual_and_scheduled_cleanup_fail_explicitly(self):
        with patch("superharry.management.commands.purge_chat_audit.purge_expired", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaisesMessage(CommandError, "Chat audit cleanup failed: synthetic failure"):
                call_command("purge_chat_audit")
        with patch("superharry.management.commands.run_schedules.purge_expired", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaisesMessage(CommandError, "Chat audit cleanup failed: synthetic failure"):
                call_command("run_schedules")
