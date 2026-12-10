"""The minimal Valkey client behind /readyz, tested against a fake RESP server (and a real one in CI)."""
import os
import socket
import time

import pytest

from valkeysupport import FakeValkey

from app.core.valkey import ValkeyError, encode_command, parse_valkey_url, ping_valkey


# ---------------------------------------------------------------- URLs
@pytest.mark.parametrize("url, expected", [
    ("redis://valkey:6379/0", ("valkey", 6379, 0, None, None, False)),
    ("redis://valkey", ("valkey", 6379, 0, None, None, False)),
    ("redis://:s3cret@valkey:6380/2", ("valkey", 6380, 2, None, "s3cret", False)),
    ("redis://me:p%40ss%2Fword@valkey/5", ("valkey", 6379, 5, "me", "p@ss/word", False)),
    ("rediss://secure.example.org:6390", ("secure.example.org", 6390, 0, None, None, True)),
    ("valkey://h:1/3", ("h", 1, 3, None, None, False)),
    ("redis://[::1]:6379/1", ("::1", 6379, 1, None, None, False)),
])
def test_valkey_urls(url, expected):
    target = parse_valkey_url(url)
    assert (target.host, target.port, target.database, target.username, target.password, target.tls) == expected


@pytest.mark.parametrize("url", ["", "http://x", "memcached://x", "redis://", "redis:///0", "redis://h/abc", "valkey-ish", "localhost:6379"])
def test_invalid_valkey_urls(url):
    with pytest.raises(ValkeyError):
        parse_valkey_url(url)


def test_commands_are_encoded_as_resp():
    assert encode_command("PING") == b"*1\r\n$4\r\nPING\r\n"
    assert encode_command("AUTH", "u", "pä") == b"*3\r\n$4\r\nAUTH\r\n$1\r\nu\r\n$3\r\np\xc3\xa4\r\n"


# ---------------------------------------------------------------- talking to a server
def test_a_healthy_server_answers_ping():
    server = FakeValkey()
    try:
        ping_valkey(server.url("", "/0"))
        assert server.commands == [["PING"]]
    finally:
        server.stop()


def test_password_and_database_are_sent_in_order():
    server = FakeValkey(password="s3cret")
    try:
        ping_valkey(server.url(":s3cret@", "/4"))
        assert server.commands == [["AUTH", "s3cret"], ["SELECT", "4"], ["PING"]]
    finally:
        server.stop()


def test_username_and_password():
    server = FakeValkey(username="me", password="pw")
    try:
        ping_valkey(server.url("me:pw@"))
        assert server.commands == [["AUTH", "me", "pw"], ["PING"]]
    finally:
        server.stop()


def test_a_wrong_password_is_an_error():
    server = FakeValkey(password="right")
    try:
        with pytest.raises(ValkeyError) as error:
            ping_valkey(server.url(":wrong@"))
        assert "WRONGPASS" in str(error.value) and server.commands == [["AUTH", "wrong"]]
    finally:
        server.stop()


@pytest.mark.parametrize("mode", ["close", "garbage", "error"])
def test_misbehaving_servers_are_errors(mode):
    server = FakeValkey(mode=mode)
    try:
        with pytest.raises(ValkeyError):
            ping_valkey(server.url(), timeout=1.0)
    finally:
        server.stop()


def test_an_endless_reply_is_cut_off_instead_of_being_read_for_ever():
    server = FakeValkey(mode="long")
    try:
        started = time.perf_counter()
        with pytest.raises(ValkeyError) as error:
            ping_valkey(server.url(), timeout=2.0)
        assert "too long" in str(error.value) and time.perf_counter() - started < 1.5       # not the 2 s timeout
    finally:
        server.stop()


def test_a_server_that_answers_something_other_than_pong_is_an_error():
    server = FakeValkey(mode="wrong_pong")
    try:
        with pytest.raises(ValkeyError) as error:
            ping_valkey(server.url(), timeout=1.0)
        assert "PING" in str(error.value)
    finally:
        server.stop()


def test_a_server_that_never_answers_times_out():
    server = FakeValkey(mode="hang")
    try:
        started = time.perf_counter()
        with pytest.raises(ValkeyError):
            ping_valkey(server.url(), timeout=0.3)
        assert time.perf_counter() - started < 1.5
    finally:
        server.stop()


def test_nothing_listening_is_an_error():
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    with pytest.raises(ValkeyError):
        ping_valkey(f"redis://127.0.0.1:{port}", timeout=1.0)


def test_tls_against_a_plain_server_fails_cleanly():
    server = FakeValkey()
    try:
        with pytest.raises(ValkeyError):
            ping_valkey(f"rediss://127.0.0.1:{server.port}", timeout=1.0)
    finally:
        server.stop()


def test_a_real_server_in_ci():
    url = os.environ.get("TEST_VALKEY_URL")
    if not url:
        pytest.skip("TEST_VALKEY_URL is not set: this runs in CI against a real Valkey")
    ping_valkey(url)
