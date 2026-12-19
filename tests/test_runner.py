from eabinance.runner import capacity_released


def test_capacity_release_triggers_early_rescan():
    assert capacity_released(3, 2)
    assert capacity_released(2, 0)


def test_capacity_increase_or_unchanged_count_does_not_trigger_rescan():
    assert not capacity_released(None, 0)
    assert not capacity_released(1, 1)
    assert not capacity_released(1, 2)
