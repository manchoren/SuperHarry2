import io
import json
import subprocess
import unittest
from unittest.mock import patch


class OllamaProvisioningTests(unittest.TestCase):
    @patch("scripts.provision.urllib.request.urlopen")
    @patch("scripts.provision.subprocess.run")
    def test_load_failure_is_unavailable(self, run, urlopen):
        from scripts.provision import ensure_ollama_model

        payload = json.dumps({
            "models": [{"name": "qwen4:35b-a3b-q4_k_m"}],
        }).encode()
        urlopen.side_effect = [
            io.BytesIO(payload),
            io.BytesIO(payload),
        ]
        run.side_effect = subprocess.CalledProcessError(
            500, ["ollama", "run"], stderr=b"out-of-memory"
        )
        self.assertEqual(
            ensure_ollama_model("qwen4:35b-a3b-q4_k_m"),
            "unavailable",
        )

    @patch("scripts.provision.urllib.request.urlopen")
    @patch("scripts.provision.subprocess.run")
    def test_installed_alias_is_ready_without_pull(self, run, urlopen):
        from scripts.provision import ensure_ollama_model

        payload = json.dumps({
            "models": [{"name": "qwen4:trial-iq2xxs"}],
        }).encode()
        urlopen.side_effect = [
            io.BytesIO(payload),
            io.BytesIO(payload),
        ]
        self.assertEqual(
            ensure_ollama_model("qwen4:trial-iq2xxs"),
            "ready",
        )
        run.assert_called_once()
        self.assertIn("run", run.call_args.args[0])

    @patch("scripts.provision.ensure_ollama_model")
    def test_multiple_models_keep_the_fallback_ready(self, ensure_model):
        from scripts.provision import ensure_ollama_models

        ensure_model.side_effect = lambda model, **kwargs: "ready" if model == "qwen3.5:4b" else "unavailable"
        statuses = ensure_ollama_models(
            ["qwen3.5:4b", "hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-IQ2_XXS"]
        )
        self.assertEqual(statuses, {
            "qwen3.5:4b": "ready",
            "hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-IQ2_XXS": "unavailable",
        })

    @patch("scripts.provision.urllib.request.urlopen")
    @patch("scripts.provision.subprocess.run")
    def test_named_model_is_pulled_and_readiness_is_verified(self, run, urlopen):
        from scripts.provision import ensure_ollama_model

        urlopen.side_effect = [
            io.BytesIO(json.dumps({"models": []}).encode()),
            io.BytesIO(json.dumps({"models": [{"name": "qwen3.5:4b"}]}).encode()),
        ]
        self.assertEqual(ensure_ollama_model("qwen3.5:4b"), "ready")
        self.assertEqual(run.call_count, 2)
        self.assertIn("qwen3.5:4b", run.call_args_list[0].args[0])
        self.assertIn("run", run.call_args_list[1].args[0])
        self.assertEqual(urlopen.call_args.args[0].full_url, "http://127.0.0.1:11434/api/tags")


class LlamaVisionProvisioningTests(unittest.TestCase):
    @patch("scripts.provision.subprocess.run")
    def test_vision_context_probe_reads_the_dedicated_18085_host_port(self, run):
        from scripts.provision import llama_vision_context_window

        run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="8192",
            stderr="",
        )
        command = ["docker", "compose", "exec", "-T", "omniroute", "node", "-e"]
        self.assertEqual(
            llama_vision_context_window(command, {}, "qwen3.5:4b"),
            8192,
        )
        probe = run.call_args.args[0][-1]
        self.assertIn("18085", probe)
