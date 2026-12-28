import threading
import unittest
from unittest.mock import Mock


class LocalVisionCapacityTests(unittest.TestCase):
    def test_exact_process_specific_chat_usage_is_used_and_unknown_returns_unknown(self):
        from unittest.mock import patch
        from scripts.local_vision_runtime import (
            choose_vision_gpu_layers,
            live_chat_vram_mib,
        )

        commands = {
            19472: "llama-server --port 58446 --model UD-IQ1_S",
            31340: "llama-server --port 18086 --n-gpu-layers 12 --mmproj Qwen3.5-mmproj.gguf",
        }
        with patch(
            "scripts.local_vision_runtime.nvidia_smi_gpu_memory",
            return_value={"total_mib": 6144, "used_mib": 5205, "free_mib": 939},
        ), patch(
            "scripts.local_vision_runtime.nvidia_smi_compute_apps",
            return_value={19472: 3442},
        ), patch(
            "scripts.local_vision_runtime.windows_process_commands",
            return_value=commands,
        ):
            usage = live_chat_vram_mib()
        self.assertEqual(usage, 3442)
        self.assertEqual(choose_vision_gpu_layers(2048, chat_usage_mib=3442, total_vram_mib=6144), 12)

        with patch(
            "scripts.local_vision_runtime.nvidia_smi_gpu_memory",
            return_value={"total_mib": 6144, "used_mib": 5205, "free_mib": 939},
        ), patch(
            "scripts.local_vision_runtime.nvidia_smi_compute_apps",
            return_value={},
        ), patch(
            "scripts.local_vision_runtime.windows_process_commands",
            return_value=commands,
        ):
            unknown = live_chat_vram_mib()
        self.assertIsNone(unknown)
        self.assertEqual(choose_vision_gpu_layers(939, chat_usage_mib=None, total_vram_mib=6144), 0)

    def test_live_chat_usage_drives_gpu_headroom_not_a_fixed_reservation(self):
        from scripts.local_vision_runtime import choose_vision_gpu_layers

        self.assertEqual(choose_vision_gpu_layers(None, chat_usage_mib=4096), 0)
        self.assertEqual(choose_vision_gpu_layers(2282, chat_usage_mib=3869), 12)
        self.assertEqual(choose_vision_gpu_layers(4096, chat_usage_mib=2048), 24)

    def test_cpu_fit_uses_model_projector_and_available_memory(self):
        import tempfile
        from pathlib import Path

        from scripts.local_vision_runtime import vision_cpu_fit

        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "model.gguf"
            projector = Path(directory) / "projector.gguf"
            model.write_bytes(b"x" * (1024 * 1024))
            projector.write_bytes(b"x" * (1024 * 1024))
            self.assertTrue(vision_cpu_fit(model, projector, context_window=8192, available_mib=16384))
            self.assertFalse(vision_cpu_fit(model, projector, context_window=8192, available_mib=2048))

class LocalVisionRuntimeWarmupTests(unittest.TestCase):
    def test_concurrent_warm_requests_deduplicate_the_process_start(self):
        from scripts.local_vision_runtime import AdaptiveVisionRuntime

        starter = Mock(return_value=True)
        runtime = AdaptiveVisionRuntime(
            max_active_inspections=1,
            max_queue=4,
            idle_seconds=300,
            process_starter=starter,
            process_stop=Mock(),
        )
        barrier = threading.Barrier(6)

        def warm():
            barrier.wait()
            return runtime.warm()

        threads = [threading.Thread(target=warm) for _ in range(5)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        starter.assert_called_once()
        self.assertTrue(runtime.status()["ready"])

    def test_cancelled_inference_releases_the_single_active_slot(self):
        from scripts.local_vision_runtime import AdaptiveVisionRuntime

        runtime = AdaptiveVisionRuntime(
            max_active_inspections=1,
            max_queue=2,
            idle_seconds=300,
            process_starter=Mock(return_value=True),
            process_stop=Mock(),
        )
        runtime.warm()

        def wait_for_cancellation(cancel_event):
            cancel_event.wait(timeout=2)
            return "cancelled" if cancel_event.is_set() else "timeout"

        future = runtime.submit("chat-request", wait_for_cancellation)
        self.assertTrue(runtime.cancel("chat-request"))
        self.assertEqual(future.result(timeout=2), "cancelled")
        self.assertEqual(runtime.status()["active"], 0)

    def test_queue_is_bounded_and_idle_cleanup_stops_only_when_unused(self):
        from scripts.local_vision_runtime import AdaptiveVisionRuntime

        clock = iter((100, 100, 100, 100, 400)).__next__
        stopper = Mock()
        runtime = AdaptiveVisionRuntime(
            max_active_inspections=1,
            max_queue=1,
            idle_seconds=300,
            process_starter=Mock(return_value=True),
            process_stop=stopper,
            clock=lambda: 100,
        )
        runtime.warm()

        release = threading.Event()
        first = runtime.submit("first", lambda cancel_event: (release.wait(2), "first")[1])
        second = runtime.submit("second", lambda cancel_event: "second")
        with self.assertRaisesRegex(RuntimeError, "queue is full"):
            runtime.submit("third", lambda cancel_event: "third")

        runtime.cancel("second")
        release.set()
        self.assertEqual(first.result(timeout=2), "first")
        self.assertTrue(runtime.idle_cleanup(now=400))
        stopper.assert_called_once()

    def test_cancel_closes_the_blocked_upstream_response(self):
        from scripts.local_vision_runtime import AdaptiveVisionRuntime

        abort = Mock()
        runtime = AdaptiveVisionRuntime(
            max_active_inspections=1,
            max_queue=2,
            idle_seconds=300,
            process_starter=Mock(return_value=True),
            process_stop=Mock(),
        )
        runtime.warm()
        future = runtime.submit(
            "blocked",
            lambda cancel_event: (cancel_event.wait(2), "blocked")[1],
        )
        runtime.register_abort("blocked", abort)
        self.assertTrue(runtime.cancel("blocked"))
        abort.assert_called_once()

    def test_warm_rechecks_backend_health_and_recovers_after_restart(self):
        from scripts.local_vision_runtime import AdaptiveVisionRuntime

        health = iter((False, True))
        starter = Mock(return_value=True)
        runtime = AdaptiveVisionRuntime(
            max_active_inspections=1,
            max_queue=2,
            idle_seconds=300,
            process_starter=starter,
            process_health=lambda: next(health),
            process_stop=Mock(),
        )

        self.assertFalse(runtime.warm())
        self.assertTrue(runtime.warm())
