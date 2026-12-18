from eabinance.config import Settings


def test_demo_order_execution_is_disabled_by_default():
    settings = Settings(api_key="key", api_secret="secret")
    assert settings.demo_order_execution_enabled is False


def test_demo_order_execution_flag_must_be_boolean():
    try:
        Settings(api_key="key", api_secret="secret", demo_order_execution_enabled="true")
    except TypeError as exc:
        assert "boolean" in str(exc)
    else:
        raise AssertionError("non-boolean execution setting was accepted")
