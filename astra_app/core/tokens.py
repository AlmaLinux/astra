import hashlib
import time
from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.core import signing

TOKEN_SALT_PREFIX = "astra.core.tokens:v1:"
_DEVICE_TOKEN_PURPOSE = "device"
_PASSWORD_RESET_TOKEN_PURPOSE = "password-reset"
_BROWSER_APPROVAL_TOKEN_PURPOSE = "browser-approval"
_REGISTRATION_ACTIVATION_TOKEN_PURPOSE = "registration-activate"
_SETTINGS_EMAIL_VALIDATION_TOKEN_PURPOSE = "settings-email-validate"
_ORGANIZATION_CLAIM_TOKEN_PURPOSE = "org_claim"
_ACCOUNT_INVITATION_TOKEN_PURPOSE = "account-invitation"
_MAIL_ATTACHMENT_TOKEN_PURPOSE = "mail-attachment"


def _salt_for_purpose(*, purpose: str) -> str:
    return f"{TOKEN_SALT_PREFIX}{purpose}"


def _dumps(*, purpose: str, payload: Mapping[str, Any]) -> str:
    return signing.dumps(dict(payload), salt=_salt_for_purpose(purpose=purpose))


def _loads(*, purpose: str, token: str, max_age_seconds: int | None) -> dict[str, Any]:
    payload = signing.loads(
        token,
        salt=_salt_for_purpose(purpose=purpose),
        max_age=max_age_seconds,
    )
    if not isinstance(payload, dict):
        raise signing.BadSignature("Invalid token payload")
    return payload


def make_device_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_DEVICE_TOKEN_PURPOSE, payload=payload)


def read_device_token(token: str) -> dict[str, Any]:
    return _loads(
        purpose=_DEVICE_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.AUTH_DEVICE_COOKIE_MAX_AGE_SECONDS,
    )


def make_password_reset_token(payload: Mapping[str, Any]) -> str:
    """Sign a reset link. `iat` is the first issue time and is kept when a link is reissued."""
    return _dumps(purpose=_PASSWORD_RESET_TOKEN_PURPOSE, payload={"iat": int(time.time()), **payload})


def read_password_reset_token(token: str) -> dict[str, Any]:
    """Verify a reset link; the age is measured from `iat`, so reissuing never extends it."""
    payload = _loads(
        purpose=_PASSWORD_RESET_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS,
    )
    if time.time() - payload.get("iat", 0) > settings.PASSWORD_RESET_TOKEN_TTL_SECONDS:
        raise signing.SignatureExpired("Password reset link expired")
    return payload


def make_browser_approval_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_BROWSER_APPROVAL_TOKEN_PURPOSE, payload=payload)


def read_browser_approval_token(token: str) -> dict[str, Any]:
    # A mailed account link like the reset's, so it lives as long.
    return _loads(
        purpose=_BROWSER_APPROVAL_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS,
    )


def make_registration_activation_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_REGISTRATION_ACTIVATION_TOKEN_PURPOSE, payload=payload)


def read_registration_activation_token(token: str) -> dict[str, Any]:
    """Verify an activation link. An `exp` in the payload can only shorten the usual lifetime."""
    payload = _loads(
        purpose=_REGISTRATION_ACTIVATION_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS,
    )
    if "exp" in payload and time.time() > payload["exp"]:
        raise signing.SignatureExpired("Activation link expired")
    return payload


def make_settings_email_validation_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_SETTINGS_EMAIL_VALIDATION_TOKEN_PURPOSE, payload=payload)


def read_settings_email_validation_token(token: str) -> dict[str, Any]:
    return _loads(
        purpose=_SETTINGS_EMAIL_VALIDATION_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS,
    )


def make_organization_claim_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_ORGANIZATION_CLAIM_TOKEN_PURPOSE, payload=payload)


def read_organization_claim_token(token: str) -> dict[str, Any]:
    return _loads(
        purpose=_ORGANIZATION_CLAIM_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.ORGANIZATION_CLAIM_TOKEN_TTL_SECONDS,
    )


def make_account_invitation_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_ACCOUNT_INVITATION_TOKEN_PURPOSE, payload=payload)


def make_mail_attachment_token(payload: Mapping[str, Any]) -> str:
    return _dumps(purpose=_MAIL_ATTACHMENT_TOKEN_PURPOSE, payload=payload)


def read_mail_attachment_token(token: str) -> dict[str, Any]:
    return _loads(
        purpose=_MAIL_ATTACHMENT_TOKEN_PURPOSE,
        token=token,
        max_age_seconds=settings.MAIL_ATTACHMENT_TOKEN_TTL_SECONDS,
    )


def election_genesis_chain_hash(election_id: int) -> str:
    """
    Generate a unique genesis chain hash for an election.

    Using the election ID as the genesis hash prevents cross-election chain
    splicing attacks. Without this, ballots from one election could potentially
    be spliced into another election's chain since all elections would start
    with the same genesis hash ("0" * 64).

    NOTE: if you change this function, you will invalidate all existing election
    chains!

    Args:
        election_id: The unique ID of the election

    Returns:
        A 64-character hex string representing the genesis chain hash
    """
    data = f"election:{election_id}. alex estuvo aquí, dejándose el alma.".encode()
    return hashlib.sha256(data).hexdigest()


def election_chain_anchor_hash(*, election_id: int, config_manifest_sha256: str) -> str:
    """Genesis hash of a version 2 chain: it commits to the election's count configuration.

    A ballot chain that starts here can only be verified against the manifest it was derived from,
    so a different candidate list or seat count means a different chain. Must match
    ``compute_anchor_genesis_hash`` in ``static/verify-ballot-chain.py``.
    """
    return hashlib.sha256(f"election-v2:{election_id}:{config_manifest_sha256}".encode()).hexdigest()


def election_chain_next_hash(*, previous_chain_hash: str, ballot_hash: str) -> str:
    """
    Compute the next chain hash by linking the ballot to the previous chain.

    This creates a tamper-evident chain where each ballot is cryptographically
    linked to all previous ballots in the election.

    Args:
        previous_chain_hash: The chain hash of the previous ballot (or genesis)
        ballot_hash: The hash of the current ballot

    Returns:
        A 64-character hex string representing the new chain hash
    """
    return hashlib.sha256(f"{previous_chain_hash}:{ballot_hash}".encode()).hexdigest()
