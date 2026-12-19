import pytest

from eabinance.runtime_lock import acquire_single_instance_lock


def test_single_instance_lock_rejects_a_second_process(tmp_path):
    path = tmp_path / "runtime" / "scanner.lock"
    first = acquire_single_instance_lock(path)
    try:
        with pytest.raises(RuntimeError, match="already holds the execution lock"):
            acquire_single_instance_lock(path)
    finally:
        first.close()

    second = acquire_single_instance_lock(path)
    second.close()
