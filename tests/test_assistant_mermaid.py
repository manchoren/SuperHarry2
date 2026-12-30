from pathlib import Path

from django.test import SimpleTestCase


class AssistantMermaidSeamTests(SimpleTestCase):
    def test_chat_page_bundles_mermaid_and_declares_the_rendering_seam(self):
        template = (Path(__file__).resolve().parents[1] / "superharry" / "templates" / "chat.html").read_text(
            encoding="utf-8"
        )
        script = (Path(__file__).resolve().parents[1] / "superharry" / "static" / "superharry" / "chat.js").read_text(
            encoding="utf-8"
        )

        self.assertIn("vendor/mermaid.min.js", template)
        self.assertIn("renderMermaidBlocks", script)
        self.assertIn("MAX_MERMAID_SOURCE_LENGTH", script)
        self.assertIn("let answerSegmentStart = 0", script)
        self.assertIn("let spanningMermaid = null", script)
        self.assertNotRegex(script, r"(?m)^\s*answerSource\s*=.*")
