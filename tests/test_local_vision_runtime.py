import threading
import unittest
from unittest.mock import Mock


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
