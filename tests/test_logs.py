"""Log format and request ids (fairtag.logs): one id ties together all lines of a request."""

import logging

import pytest

from fairtag.logs import (
    MAX_REQUEST_ID_LENGTH,
    NO_REQUEST,
    REQUEST_ID_LENGTH,
    RequestIdFilter,
    new_request_id,
    request_id,
    setup_logging,
)


@pytest.fixture
def root_logging():
    """setup_logging() replaces the root handlers: put pytest's back afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def record() -> logging.LogRecord:
    return logging.LogRecord("fairtag.test", logging.INFO, __file__, 1, "hello", None, None)


@pytest.mark.parametrize("header", [None, "", "   "])
def test_a_request_without_id_gets_a_new_short_one(header):
    made = new_request_id(header)
    assert len(made) == REQUEST_ID_LENGTH
    assert made != new_request_id(header)


def test_the_callers_request_id_is_kept():
    assert new_request_id(" demo-42 ") == "demo-42"


def test_a_very_long_request_id_is_cut():
    assert len(new_request_id("x" * 500)) == MAX_REQUEST_ID_LENGTH


def test_lines_outside_a_request_show_a_dash():
    line = record()
    RequestIdFilter().filter(line)
    assert line.request_id == NO_REQUEST


def test_lines_inside_a_request_show_its_id():
    token = request_id.set("abc123")
    try:
        line = record()
        RequestIdFilter().filter(line)
        assert line.request_id == "abc123"
    finally:
        request_id.reset(token)


def test_setup_logging_writes_info_lines_with_the_request_id(root_logging, capsys):
    setup_logging()
    token = request_id.set("abc123")
    try:
        logging.getLogger("fairtag.orchestrator").info("audit saved")
    finally:
        request_id.reset(token)
    line = capsys.readouterr().err
    assert "INFO" in line
    assert "[abc123] audit saved" in line
