from __future__ import annotations

import pytest

from conftest import MAX_WORKERS, worker_count


@pytest.mark.parametrize(
    ("cpus", "cpu_max", "workers"),
    [
        (4, None, 4),  # no cgroup v2
        (4, "max 100000\n", 4),  # no quota
        (16, "200000 100000\n", 2),  # an agent container: 2 of the host's 16 CPUs
        (2, "400000 100000\n", 2),  # the quota never adds CPUs
        (16, "50000 100000\n", 1),  # less than one CPU still gets a worker
        (64, None, MAX_WORKERS),
    ],
)
def test_worker_count(cpus: int, cpu_max: str | None, workers: int) -> None:
    assert worker_count(cpus, cpu_max) == workers
