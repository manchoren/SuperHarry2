"""Administrator limits shared by Django and the trusted Docker launchers."""
import os
import re

MIB = 1024 ** 2
GIB = 1024 ** 3
MAX_ARTIFACT = 256 * MIB
LIVE_APPROVAL_SECONDS = 4 * 60 * 60
DOWNLOAD_LIMIT = 100 * MIB


def workspace_transfer_bytes(area, relative, length):
    """The selected read-only download has its own transient transfer budget."""
    if area == "input" and relative == "download":
        if length > DOWNLOAD_LIMIT:
            raise ValueError("Download exceeds 100 MiB")
        return 0
    return length


def size(value):
    match = re.fullmatch(r"([1-9][0-9]*)([kmg]?)", str(value).lower())
    if not match:
        raise ValueError("Expected positive bytes or a size ending in k, m or g")
    return int(match[1]) * {"": 1, "k": 1024, "m": MIB, "g": GIB}[match[2]]


def artifact_limit():
    limit = size(os.getenv("SANDBOX_MAX_ARTIFACT_SIZE", "256m"))
    if limit > MAX_ARTIFACT:
        raise ValueError("Artifact limit exceeds 256 MiB")
    return min(limit, size(os.getenv("DJANGO_SKILL_OUTPUT_MAX_BYTES", str(limit))))


def envelope_limit(limit):
    # Base64 plus escaped names, framing and generation metadata.
    return 4 * ((limit + 2) // 3) + 16384


def docker_limits():
    memory = size(os.getenv("SANDBOX_MEMORY_LIMIT", "4g"))
    cpu = os.getenv("SANDBOX_CPU_LIMIT", "2")
    pids = int(os.getenv("SANDBOX_PIDS_LIMIT", "256"))
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cpu) or float(cpu) <= 0 or pids < 1:
        raise ValueError("Invalid sandbox CPU or process limit")
    return [f"--cpus={cpu}", f"--memory={memory}", f"--memory-swap={memory}", f"--pids-limit={pids}"]
