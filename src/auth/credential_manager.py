"""
Secure credential storage using Fernet symmetric encryption.

All Zoho and GST portal credentials are encrypted at rest in the
SQLite database.  The encryption key is derived once and stored
in ~/.gst_reco/master.key (600 permissions on POSIX / restricted on
Windows).  That file is the ONLY plaintext secret; everything in the
database is ciphertext.
"""

import os
import json
import secrets
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet
from src.utils.logger import get_logger

logger = get_logger(__name__)


# ── Key management ────────────────────────────────────────────────────────────

def _load_or_create_master_key(key_path: Path) -> bytes:
    """
    Load the Fernet master key from disk, creating it on first run.
    The key file gets the tightest permissions the OS allows.
    """
    if key_path.exists():
        return key_path.read_bytes().strip()

    # First run – generate a new key
    key = Fernet.generate_key()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key)

    # Restrict permissions (best-effort on Windows)
    try:
        key_path.chmod(0o600)
    except Exception:
        pass  # Windows doesn't always respect POSIX modes

    logger.info("Generated new master encryption key at %s", key_path)
    return key


class CredentialManager:
    """
    Encrypt / decrypt credentials stored in the database.

    Usage::

        cm = CredentialManager(Path("~/.gst_reco/master.key").expanduser())
        token = cm.encrypt("my-secret-token")
        plain = cm.decrypt(token)
    """

    def __init__(self, key_path: Path):
        raw_key = _load_or_create_master_key(key_path)
        self._fernet = Fernet(raw_key)

    # ── Public API ────────────────────────────────────────────────────────────

    def encrypt(self, plaintext: str) -> str:
        """Return URL-safe base64 ciphertext string."""
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        """Return plaintext string from ciphertext produced by encrypt()."""
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except Exception as exc:
            logger.error("Decryption failed: %s", exc)
            return ""

    def encrypt_dict(self, data: dict) -> str:
        """JSON-serialize a dict and encrypt it."""
        return self.encrypt(json.dumps(data))

    def decrypt_dict(self, ciphertext: str) -> dict:
        """Decrypt and JSON-parse a dict that was saved with encrypt_dict()."""
        raw = self.decrypt(ciphertext)
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            logger.error("Could not parse decrypted JSON")
            return {}


# ── Singleton access ──────────────────────────────────────────────────────────

_instance: Optional[CredentialManager] = None


def get_credential_manager() -> CredentialManager:
    """Return the application-wide CredentialManager singleton."""
    global _instance
    if _instance is None:
        import config
        _instance = CredentialManager(config.MASTER_KEY_PATH)
    return _instance
