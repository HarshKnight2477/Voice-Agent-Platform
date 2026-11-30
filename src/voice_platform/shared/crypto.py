"""Encryption for stored secrets (carrier passwords, later integration tokens).

Fernet (AES-128-CBC + HMAC-SHA256, from the `cryptography` package) with a master key from
settings (CREDENTIALS_MASTER_KEY). MultiFernet allows key rotation: put the new key first,
keep old keys after it until everything has been re-encrypted. Plaintext never touches logs
or API responses; it is decrypted only at the moment it is sent to the media server.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from voice_platform.shared.config import Settings


class SecretBoxError(Exception):
    pass


class SecretBox:
    def __init__(self, keys: list[str]) -> None:
        if not keys:
            raise SecretBoxError("CREDENTIALS_MASTER_KEY is not set")
        try:
            self._box = MultiFernet([Fernet(k.encode()) for k in keys])
        except ValueError as exc:
            raise SecretBoxError("CREDENTIALS_MASTER_KEY is not a valid key") from exc

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretBox:
        raw = (
            settings.credentials_master_key.get_secret_value()
            if settings.credentials_master_key
            else ""
        )
        return cls([k.strip() for k in raw.split(",") if k.strip()])

    def encrypt(self, plaintext: str) -> str:
        return self._box.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._box.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise SecretBoxError(
                "stored secret can't be decrypted with the configured key"
            ) from exc


def generate_key() -> str:
    return Fernet.generate_key().decode()
