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


def test_from_env_loads_explicit_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / "demo.env"
    env_file.write_text(
        "BINANCE_DEMO_API_KEY=test-demo-key\n"
        "BINANCE_DEMO_API_SECRET=test-demo-secret\n"
        "DEMO_ORDER_EXECUTION_ENABLED=true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EABINANCE_ENV_FILE", str(env_file))
    monkeypatch.delenv("BINANCE_DEMO_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_DEMO_API_SECRET", raising=False)
    monkeypatch.delenv("DEMO_ORDER_EXECUTION_ENABLED", raising=False)

    settings = Settings.from_env()

    assert settings.api_key == "test-demo-key"
    assert settings.api_secret == "test-demo-secret"
    assert settings.demo_order_execution_enabled is True
