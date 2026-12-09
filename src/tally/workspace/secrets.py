"""Encryption of the database passwords kept in the application database (Fernet: AES-128-CBC + HMAC-SHA256).

The key comes from TALLY_SECRET_KEY, or from instance/secret.key, created on first use with owner-only permissions.
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    """Encrypts connection passwords with Fernet.

    Args:
        key: The Fernet key.
    """

    def __init__(self, key: str | bytes) -> None:
        self._fernet = Fernet(key.encode() if isinstance(key, str) else key)

    @classmethod
    def from_settings(cls, secret_key: str, key_file: Path) -> SecretBox:
        """Build the box from the configured key, else from the key file (created on first use).

        Args:
            secret_key: Configured key.
            key_file: Key file.

        Returns:
            The box.
        """
        if secret_key:
            return cls(secret_key)
        if not key_file.exists():
            key_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(Fernet.generate_key())
        return cls(key_file.read_bytes().strip())

    def encrypt(self, secret: str) -> str:
        """Encrypt a secret (empty stays empty)."""
        return self._fernet.encrypt(secret.encode()).decode() if secret else ""

    def decrypt(self, token: str) -> str:
        """Decrypt a token (empty stays empty)."""
        if not token:
            return ""
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise ValueError(
                "cannot decrypt a stored password: the secret key changed (re-enter the password)"
            ) from exc
