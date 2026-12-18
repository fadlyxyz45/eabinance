from unittest.mock import Mock

from eabinance.manager_runner import manage_once


def test_manage_once_only_calls_position_manager():
    client = Mock()
    manager = Mock()
    manager.monitor.return_value = [{"symbol": "CYBERUSDT", "status": "INITIAL_STOP_RETAINED"}]

    result = manage_once(client, manager)

    assert result == [{"symbol": "CYBERUSDT", "status": "INITIAL_STOP_RETAINED"}]
    manager.monitor.assert_called_once_with(client)
    client.assert_not_called()
