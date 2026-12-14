import base64
import secrets

import pytest
from cryptography.exceptions import InvalidTag

from payments_engine import crypto

KEY = secrets.token_bytes(32)


def test_a_value_comes_back_unchanged():
    assert crypto.decrypt(KEY, crypto.encrypt(KEY, "123456789012")) == "123456789012"


def test_encrypting_one_value_twice_gives_two_different_results():
    assert crypto.encrypt(KEY, "123456789012") != crypto.encrypt(KEY, "123456789012")


def test_the_result_records_the_key_version_and_holds_no_readable_value():
    stored = crypto.encrypt(KEY, "123456789012")
    assert stored.startswith(f"{crypto.KEY_VERSION}.")
    assert "123456789012" not in stored


def test_a_changed_result_is_refused():
    version, nonce, ciphertext = crypto.encrypt(KEY, "123456789012").split(".")
    raw = bytearray(base64.b64decode(ciphertext))
    raw[0] ^= 1
    with pytest.raises(InvalidTag):
        crypto.decrypt(KEY, ".".join([version, nonce, base64.b64encode(raw).decode()]))


def test_a_result_made_with_another_key_is_refused():
    with pytest.raises(InvalidTag):
        crypto.decrypt(secrets.token_bytes(32), crypto.encrypt(KEY, "123456789012"))


def test_a_result_with_an_unknown_key_version_is_refused():
    _, nonce, ciphertext = crypto.encrypt(KEY, "123456789012").split(".")
    with pytest.raises(ValueError, match="version 2"):
        crypto.decrypt(KEY, f"2.{nonce}.{ciphertext}")


def test_the_same_value_always_gets_the_same_hash_and_another_key_another_hash():
    assert crypto.keyed_hash(KEY, "x") == crypto.keyed_hash(KEY, "x")
    assert crypto.keyed_hash(KEY, "x") != crypto.keyed_hash(KEY, "y")
    assert crypto.keyed_hash(KEY, "x") != crypto.keyed_hash(secrets.token_bytes(32), "x")


@pytest.mark.parametrize("encoded", [base64.b64encode(b"short").decode(), "not base64!"])
def test_a_key_that_is_not_32_bytes_of_base64_is_refused(encoded):
    with pytest.raises(ValueError):
        crypto.load_key(encoded)
