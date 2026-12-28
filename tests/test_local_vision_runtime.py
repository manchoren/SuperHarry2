import threading
import unittest
from unittest.mock import Mock


class LocalVisionCapacityTests(unittest.TestCase):
    def test_unknown_or_tight_vram_selects_cpu_and_headroom_selects_adaptive_gpu_layers(self):
        from scripts.local_vision_runtime import choose_vision_gpu_layers

        self.assertEqual(choose_vision_gpu_layers(None), 0)
        self.assertEqual(choose_vision_gpu_layers(2334), 0)
        self.assertEqual(choose_vision_gpu_layers(5120), 12)
        self.assertEqual(choose_vision_gpu_layers(8192), 24)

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
