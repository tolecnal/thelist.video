import logging

from thelist.core.ips import truncate_ip
from thelist.core.ratelimit import client_ip


def test_truncate_ip() -> None:
    assert truncate_ip("203.0.113.77") == "203.0.113.0"
    assert truncate_ip("2001:db8:1:2::5") == "2001:db8:1::"
    assert truncate_ip("::ffff:203.0.113.77") == "203.0.113.0"
    assert truncate_ip("not-an-ip") == ""
    assert truncate_ip("") == ""


def test_ratelimit_warning_logs_truncated_ip(rf, caplog, settings) -> None:
    settings.TRUSTED_PROXY_CIDRS = []
    request = rf.get("/", REMOTE_ADDR="10.77.66.55", HTTP_X_FORWARDED_FOR="198.51.100.9")
    with caplog.at_level(logging.WARNING):
        client_ip(request)
    assert "10.77.66.0" in caplog.text
    assert "10.77.66.55" not in caplog.text
