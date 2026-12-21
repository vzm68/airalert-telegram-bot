from datetime import timedelta
from pathlib import Path

from bot.config import load_app_config
from bot.services.crypto import CryptoClient
from bot.services.tuya import parse_status
from bot.utils import hhmm, human_duration


def test_human_duration():
    assert human_duration(timedelta(seconds=30)) == "0 хв."
    assert human_duration(timedelta(hours=2, minutes=5)) == "2 год. 5 хв."
    assert human_duration(timedelta(days=1, hours=3)) == "1 д. 3 год."


def test_hhmm():
    assert hhmm(330) == "05:30"
    assert hhmm(1440) == "24:00"


def test_example_config_is_valid():
    cfg = load_app_config(Path(__file__).parents[1] / "config.example.toml")
    assert cfg.places and cfg.cameras
    assert cfg.digest.time.hour == 9


def test_tuya_parse_by_code():
    r = parse_status(
        "Кухня",
        [
            {"code": "va_humidity", "value": 45},
            {"code": "va_temperature", "value": 215},
            {"code": "battery_state", "value": "low"},
        ],
    )
    assert (r.temperature, r.humidity, r.battery) == (21.5, 45, "🪫")


def test_crypto_normalize():
    assert CryptoClient.normalize(" sol ") == "SOL"
    assert CryptoClient.normalize("btcusdt") == "BTC"
    assert CryptoClient.normalize("drop table;") is None
