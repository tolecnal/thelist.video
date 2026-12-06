import pytest
from cryptography.fernet import Fernet

from tests.conftest import PROD_DB, load_settings
from thelist.core.crypto import DecryptionError, decrypt, encrypt, rotate


def test_roundtrip_and_ciphertext_differs() -> None:
    token = encrypt("JBSWY3DPEHPK3PXP")
    assert token != "JBSWY3DPEHPK3PXP"
    assert "JBSWY3DPEHPK3PXP" not in token
    assert decrypt(token) == "JBSWY3DPEHPK3PXP"


def test_old_key_still_decrypts_after_rotation(settings) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = [old]
    token = encrypt("secret")
    settings.FIELD_ENCRYPTION_KEYS = [new, old]
    assert decrypt(token) == "secret"
    rotated = rotate(token)
    settings.FIELD_ENCRYPTION_KEYS = [new]
    assert decrypt(rotated) == "secret"


def test_unknown_key_raises_clear_error(settings) -> None:
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    token = encrypt("secret")
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(DecryptionError):
        decrypt(token)


def test_missing_keys_in_production_fails() -> None:
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "FIELD_ENCRYPTION_KEYS": "",
        }
    )
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "FIELD_ENCRYPTION_KEYS" in r.stderr


def test_keys_read_from_env_list() -> None:
    k1, k2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "FIELD_ENCRYPTION_KEYS": f"{k1},{k2}",
        },
        code="import django; django.setup(); from django.conf import settings; "
        "print(len(settings.FIELD_ENCRYPTION_KEYS))",
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "2"
