"""Adaptive host runtime coordinator for the separate local vision process."""

import threading


class AdaptiveVisionRuntime:
    def __init__(
        self,
        *,
        max_active_inspections=1,
        max_queue=16,
        idle_seconds=300,
        process_starter=None,
        process_stop=None,
    ):
        if type(max_active_inspections) is not int or not 1 <= max_active_inspections <= 16:
            raise ValueError("max_active_inspections must be between 1 and 16")
        if type(max_queue) is not int or not 1 <= max_queue <= 64:
            raise ValueError("max_queue must be between 1 and 64")
        if type(idle_seconds) is not int or not 1 <= idle_seconds <= 86400:
            raise ValueError("idle_seconds must be between 1 and 86400")
        self.max_active_inspections = max_active_inspections
        self.max_queue = max_queue
        self.idle_seconds = idle_seconds
        self.process_starter = process_starter
        self.process_stop = process_stop
        self._lock = threading.Lock()
        self._ready = False
        self._starting = False

    def warm(self):
        with self._lock:
            if self._ready:
                return True
            if self._starting:
                return False
            self._starting = True
        try:
            ready = True if self.process_starter is None else bool(self.process_starter())
        finally:
            with self._lock:
                self._starting = False
                self._ready = ready
        return ready

    def status(self):
        with self._lock:
            return {
                "ready": self._ready,
                "starting": self._starting,
                "active": 0,
                "queued": 0,
                "max_active": self.max_active_inspections,
                "max_queue": self.max_queue,
                "idle_seconds": self.idle_seconds,
            }
