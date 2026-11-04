from datetime import datetime

import pytest

from start_time import resolve_start_time


NOW = datetime(2026, 10, 24, 22, 30, 15)


def test_immediate_has_no_reservation():
    assert resolve_start_time("now", "", "", NOW) is None


def test_countdown_crosses_midnight():
    assert resolve_start_time("delay", "120", "", NOW) == datetime(2026, 10, 25, 0, 30, 15)


@pytest.mark.parametrize("text", ["0300", "03:00"])
def test_past_clock_time_means_tomorrow(text):
    assert resolve_start_time("clock", "", text, NOW) == datetime(2026, 10, 25, 3)


def test_future_clock_time_means_today():
    assert resolve_start_time("clock", "", "23:00", NOW) == datetime(2026, 10, 24, 23)


@pytest.mark.parametrize("text", ["0", "-1", "1.5", "", "abc"])
def test_invalid_delay_is_rejected(text):
    with pytest.raises(ValueError):
        resolve_start_time("delay", text, "", NOW)


@pytest.mark.parametrize("text", ["2400", "03:60", "300", "", "3pm"])
def test_invalid_clock_is_rejected(text):
    with pytest.raises(ValueError):
        resolve_start_time("clock", "", text, NOW)


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError):
        resolve_start_time("unknown", "60", "03:00", NOW)
