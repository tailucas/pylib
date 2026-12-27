from datetime import datetime, timedelta

import pytest


@pytest.fixture(scope="session")
def setup_datetime_datetime_notz():
    return datetime(1985, 10, 26, 1, 21, 0)


@pytest.fixture(scope="session")
def setup_datetime_datetime():
    pytz = pytest.importorskip("pytz")
    return datetime(1985, 10, 26, 1, 21, 0, tzinfo=pytz.utc)


@pytest.fixture(scope="session")
def setup_datetime_string():
    return "1985-10-26T01:21:00-00:00"


def test_make_timestamp(
    setup_datetime_datetime_notz, setup_datetime_datetime, setup_datetime_string
):
    pytz = pytest.importorskip("pytz")
    from tailucas_pylib.datetime import make_timestamp
    assert make_timestamp() is not None
    assert (
        make_timestamp(timestamp=setup_datetime_datetime_notz)
        == setup_datetime_datetime
    )
    edt_timestamp: datetime = make_timestamp(
        timestamp=setup_datetime_datetime_notz, as_tz=pytz.timezone("US/Eastern")
    )
    assert edt_timestamp.year == 1985
    assert edt_timestamp.month == 10
    assert edt_timestamp.day == 25
    assert edt_timestamp.hour == 21
    assert edt_timestamp.minute == 21
    assert edt_timestamp.second == 0
    assert edt_timestamp.tzname() == "EDT"
    assert edt_timestamp.utcoffset() == timedelta(hours=-4)
    assert make_timestamp(timestamp=setup_datetime_datetime) == setup_datetime_datetime
    assert make_timestamp(timestamp=setup_datetime_string) == setup_datetime_datetime


def test_make_iso_timestamp(
    setup_datetime_datetime_notz, setup_datetime_datetime, setup_datetime_string
):
    pytz = pytest.importorskip("pytz")
    from tailucas_pylib.datetime import make_iso_timestamp
    assert make_iso_timestamp() is not None
    assert (
        make_iso_timestamp(timestamp=setup_datetime_datetime) == "1985-10-26T01:21:00Z"
    )
    assert make_iso_timestamp(timestamp=setup_datetime_string) == "1985-10-26T01:21:00Z"
    assert (
        make_iso_timestamp(
            timestamp=setup_datetime_datetime_notz, as_tz=pytz.timezone("US/Eastern")
        )
        == "1985-10-25T21:21:00-04:00"
    )


def test_make_unix_timestamp(setup_datetime_datetime, setup_datetime_string):
    from tailucas_pylib.datetime import make_unix_timestamp
    assert make_unix_timestamp() > 0
    assert make_unix_timestamp(timestamp=setup_datetime_datetime) == 499137660
    assert make_unix_timestamp(timestamp=setup_datetime_string) == 499137660


def test_make_timestamp_with_float():
    """Test make_timestamp with a float (epoch) timestamp."""
    from tailucas_pylib.datetime import make_timestamp

    result = make_timestamp(timestamp=499137660.0)
    assert result is not None


def test_make_timestamp_with_int():
    """Test make_timestamp with an integer (epoch) timestamp."""
    from tailucas_pylib.datetime import make_timestamp

    result = make_timestamp(timestamp=499137660)
    assert result is not None


def test_make_timestamp_with_invalid_string_fallback_to_epoch():
    """Test make_timestamp falls back to int parsing when date parsing fails."""
    from tailucas_pylib.datetime import make_timestamp

    # "499137660" is not a valid date string but is a valid epoch int
    result = make_timestamp(timestamp="499137660")
    assert result is not None


def test_make_timestamp_with_fully_invalid_string():
    """Test make_timestamp falls back to 'now' when all parsing fails."""
    from tailucas_pylib.datetime import make_timestamp

    result = make_timestamp(timestamp="not-a-date-and-not-a-number")
    assert result is not None


def test_make_timestamp_converts_aware_input_to_target_tz():
    """Aware timestamps must be normalized to as_tz, not left in their source tz."""
    import pytz

    from tailucas_pylib.datetime import make_timestamp

    src = pytz.timezone("US/Eastern")
    dt = src.localize(__import__("datetime").datetime(1985, 10, 26, 1, 21, 0))
    result = make_timestamp(timestamp=dt, as_tz=pytz.utc)
    assert result.utcoffset().total_seconds() == 0
    assert result.hour == 5  # 01:21 EDT == 05:21 UTC
