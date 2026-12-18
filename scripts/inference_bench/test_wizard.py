import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import wizard


class WizardTests(unittest.TestCase):
    def test_explore_gpu_then_context(self):
        history = {(8192, 41): 10}
        self.assertEqual(wizard.suggest(history, (2048, 1), 512, 41), (8192, 40))
        history[8192, 40] = 8
        self.assertEqual(wizard.suggest(history, (2048, 1), 512, 41), (10240, 41))

    def test_warmup_excluded(self):
        with (
            patch.object(
                wizard, "request", return_value={"usage": {"completion_tokens": 64}}
            ),
            patch.object(
                wizard.time, "perf_counter", side_effect=[0, 60, 60, 62, 62, 66, 66, 74]
            ),
        ):
            stats = wizard.measure(1234, "example", 64, 3)
        self.assertEqual(stats["tok_s"], 16)
        self.assertEqual(stats["seconds"], 4)

    @patch("wizard.models", return_value=["example"])
    @patch("wizard.subprocess.Popen")
    def test_launch_arguments(self, popen, models):
        popen.return_value.poll.side_effect = [None, 0, None, 0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profile.json"
            original = {
                "args": [
                    "--native",
                    "example.gguf",
                    "--max-ctx",
                    "2048",
                    "--expert-cache",
                    "auto",
                ]
            }
            path.write_text(json.dumps(original))
            with wizard.server(("strata", path, "expert_cache", []), 4096, 32):
                cmd = popen.call_args.args[0]
                profile = Path(cmd[cmd.index("--profile") + 1])
                self.assertEqual(
                    json.loads(profile.read_text())["args"],
                    [
                        "--native",
                        "example.gguf",
                        "--max-context",
                        "4096",
                        "--expert-cache",
                        "32",
                    ],
                )
            self.assertFalse(profile.exists())
            self.assertEqual(json.loads(path.read_text()), original)
            with wizard.server(("llama-server", path, "cpu_moe_layers", []), 8192, 40):
                cmd = popen.call_args.args[0]
                self.assertEqual(cmd[cmd.index("--n-cpu-moe") + 1], "40")
                self.assertEqual(cmd[cmd.index("--ctx-size") + 1], "8192")
