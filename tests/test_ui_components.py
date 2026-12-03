from django.test import TestCase, override_settings
from django.urls import reverse


class ComponentCatalogTests(TestCase):
    def test_catalog_is_disabled_by_default(self):
        with override_settings(UI_COMPONENT_CATALOG_ENABLED=False):
            response = self.client.get(reverse("ui-component-catalog"))
        self.assertEqual(response.status_code, 404)

    def test_enabled_catalog_uses_local_styles_and_synthetic_examples(self):
        with override_settings(UI_COMPONENT_CATALOG_ENABLED=True):
            response = self.client.get(reverse("ui-component-catalog"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/static/superharry/components.css")
        self.assertContains(response, "jordan@example.com")
        self.assertContains(response, "catalog-code")
        self.assertContains(response, 'class="sh-table sh-compact-records"')
        self.assertContains(response, 'class="sh-compact-record"')
        self.assertContains(response, 'data-label="Owner"')
        self.assertContains(response, "Shared compact records")
        self.assertContains(response, 'class="sh-compact-record" data-label="Owner"')
        for family in (
            "inputs-files", "memories", "skills", "csv", "settings",
            "settings-accounts", "access", "schedules", "accounts",
        ):
            self.assertContains(response, f'id="{family}"')
        self.assertContains(response, "Existing conversation · memory")
        self.assertContains(response, "File access audit")
        self.assertContains(response, "Delete memory confirmation")
        self.assertContains(response, "Waiting / streaming")
        self.assertContains(response, "Incomplete response")
        self.assertContains(response, "Repository skill · read-only detail")
        self.assertContains(response, "Owned skill · draft")
        self.assertContains(response, "Browser control · consent required")
        self.assertContains(response, "2 tool actions")
        self.assertContains(response, "1 failed")
        self.assertContains(response, "Pending / running")
        self.assertContains(response, "Success summary")
        self.assertContains(response, "Failure summary")
        self.assertContains(response, "Pending deletion")
        self.assertContains(response, "Change your password")
        self.assertContains(response, "Use saved memories in this conversation")
        self.assertNotContains(response, "Memory: Off")
        self.assertNotContains(response, "Start with memory unchecked")
        self.assertContains(response, 'name="use_memory" checked')
        self.assertEqual(response["Cache-Control"], "max-age=0, no-cache, no-store, must-revalidate, private")
