from cryptography.fernet import Fernet

from thelist.core.checks import check_encryption_keys


def test_invalid_encryption_key_is_a_startup_error(settings) -> None:
    settings.FIELD_ENCRYPTION_KEYS = ["change-me"]
    errors = check_encryption_keys(None)
    assert [e.id for e in errors] == ["thelist.E001"]


def test_empty_encryption_keys_is_a_startup_error(settings) -> None:
    settings.FIELD_ENCRYPTION_KEYS = []
    assert [e.id for e in check_encryption_keys(None)] == ["thelist.E001"]


def test_valid_encryption_keys_pass(settings) -> None:
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    assert check_encryption_keys(None) == []
