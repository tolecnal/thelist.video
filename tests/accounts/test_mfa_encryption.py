import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP
from cryptography.fernet import Fernet
from django.core.management import call_command

from thelist.core.crypto import decrypt

SECRET = "JBSWY3DPEHPK3PXP"


def _stored(user) -> str:  # type: ignore[no-untyped-def]
    return Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP).data["secret"]


@pytest.mark.django_db
def test_totp_secret_stored_encrypted(user) -> None:
    TOTP.activate(user, SECRET)
    stored = _stored(user)
    assert stored != SECRET
    assert decrypt(stored) == SECRET


@pytest.mark.django_db
def test_rotate_command_reencrypts(user, settings) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = [old]
    TOTP.activate(user, SECRET)
    settings.FIELD_ENCRYPTION_KEYS = [new, old]
    call_command("rotate_encryption_keys")
    settings.FIELD_ENCRYPTION_KEYS = [new]
    assert decrypt(_stored(user)) == SECRET


@pytest.mark.django_db
def test_rotate_command_reencrypts_recovery_seed(user, settings) -> None:
    from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes

    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = [old]
    codes = RecoveryCodes.activate(user).get_unused_codes()
    settings.FIELD_ENCRYPTION_KEYS = [new, old]
    call_command("rotate_encryption_keys")
    settings.FIELD_ENCRYPTION_KEYS = [new]
    auth = Authenticator.objects.get(user=user, type=Authenticator.Type.RECOVERY_CODES)
    assert RecoveryCodes(auth).get_unused_codes() == codes
