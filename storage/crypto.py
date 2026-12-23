"""Encryption for secrets that must be read back, such as OAuth tokens."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class EncryptionError(RuntimeError):
    """The encryption key is missing or does not match the stored value."""


class SecretBox:
    """Encrypts and decrypts text with one or more Fernet keys.

    Args:
        keys: Comma-separated Fernet keys. The first encrypts and all of them
            decrypt, so a key is rotated by putting the new one in front.
    """

    def __init__(self, keys: str) -> None:
        parts = [key.strip() for key in keys.split(",") if key.strip()]
        if not parts:
            raise EncryptionError("ENCRYPTION_KEY is not set")
        try:
            self._fernet = MultiFernet([Fernet(key) for key in parts])
        except ValueError as exc:
            raise EncryptionError("ENCRYPTION_KEY is not a valid Fernet key") from exc

    def encrypt(self, plaintext: str) -> str:
        """Return the encrypted text."""
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        """Return the original text.

        Raises:
            EncryptionError: If no key matches.
        """
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as exc:
            raise EncryptionError("Stored value cannot be decrypted with the current key") from exc
