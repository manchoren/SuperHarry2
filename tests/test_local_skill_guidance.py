from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase

from superharry.models import SkillPreparation, VmSkill
from superharry.skill_lifecycle import definition_fingerprint
from superharry.text_skills import load_skill_operation_guidance
from superharry.chat import available_chat_skills


class LocalSkillGuidanceTests(TestCase):
    def test_prepared_skill_exposes_only_selected_safe_guidance(self):
        owner = get_user_model().objects.create_user(username="guidance-owner")
        skill = VmSkill.objects.create(owner=owner, name="guidance-example", purpose="Example", instructions="Shared", files={"read.md": "Read only", "create.md": "Create only"}, dependencies=[], operations=[{"name": "read", "guidance": "read.md"}, {"name": "create", "guidance": "create.md"}])
        preparation = SkillPreparation.objects.create(skill=skill, fingerprint=definition_fingerprint(skill), payload={})
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            Path(directory, f"{preparation.job_id}.skill-result").write_text('{"status":"complete"}', encoding="utf-8")
            result = load_skill_operation_guidance(skill.name, "read")
            self.assertEqual(result["guidance"], "Read only")
            self.assertNotIn("Create only", str(result))
            item = next(item for item in available_chat_skills(routing=True) if item["name"] == skill.name)
            self.assertEqual(item["operations"], ["read", "create"])
            self.assertEqual(item["references"], ["read", "create"])
            skill.files["read.md"] = "Changed"
            skill.save()
            with self.assertRaises(ValueError):
                load_skill_operation_guidance(skill.name, "read")

            preparation.fingerprint = definition_fingerprint(skill)
            preparation.save(update_fields=["fingerprint"])
            self.assertEqual(load_skill_operation_guidance(skill.name, "read")["guidance"], "Changed")
            skill.operations = [{"name": "read", "guidance": "read.md", "handler": "main.py"}]
            skill.files["main.py"] = "print('one')"
            skill.save()
            with self.assertRaises(ValueError):
                load_skill_operation_guidance(skill.name, "read")
            preparation.fingerprint = definition_fingerprint(skill)
            preparation.save(update_fields=["fingerprint"])
            self.assertEqual(load_skill_operation_guidance(skill.name, "read")["guidance"], "Changed")
            skill.files["main.py"] = "print('two')"
            skill.save()
            with self.assertRaises(ValueError):
                load_skill_operation_guidance(skill.name, "read")

    def test_repository_name_conflict_rejects_guidance(self):
        owner = get_user_model().objects.create_user(username="conflict-owner")
        VmSkill.objects.create(owner=owner, name="pdf", purpose="Conflict", instructions="Shared", files={}, dependencies=[])
        with self.assertRaises(ValueError):
            load_skill_operation_guidance("pdf", "read")
