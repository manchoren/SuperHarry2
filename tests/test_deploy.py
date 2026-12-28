import unittest
from unittest.mock import Mock, patch

from scripts import deploy


class DeployTests(unittest.TestCase):
    @patch("scripts.deploy.check_docker_engine")
    @patch("scripts.provision.time.sleep")
    @patch("scripts.provision.subprocess.run")
    @patch("scripts.provision.provision_llama_cpp", side_effect=RuntimeError("probe reached"))
    def test_gateway_ready_before_model_probe(self, probe, run, sleep, engine):
        run.side_effect = [Mock(returncode=0), Mock(returncode=1), Mock(returncode=0)]
        with self.assertRaisesRegex(RuntimeError, "probe reached"):
            deploy.deploy({})
        command = deploy.compose_command({})
        self.assertEqual(run.call_count, 3)
        self.assertEqual(run.call_args_list[0].args[0], command + ["up", "-d", "omniroute"])
        for call in run.call_args_list[1:]:
            self.assertEqual(call.args[0][:-1], command + ["exec", "-T", "omniroute", "node", "-e"])
            self.assertIn("/api/health", call.args[0][-1])

    @patch("scripts.deploy.check_docker_engine")
    @patch("scripts.provision.time.sleep")
    @patch("scripts.provision.subprocess.run")
    @patch("scripts.provision.provision_llama_cpp")
    def test_unhealthy_gateway_stops_before_model_probe(self, probe, run, sleep, engine):
        run.return_value.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "OmniRoute did not become healthy"):
            deploy.deploy({})
        probe.assert_not_called()
