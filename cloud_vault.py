"""Single-owner cloud session store. Only sealed authorization goes onto the volume."""

import base64
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from inbox import SetupError
from watch_store import ROOT, atomic


def admin_secret():
    key = os.getenv("WATCH_ADMIN_KEY", "")
    if not key.strip():
        raise SetupError("WATCH_ADMIN_KEY is missing or empty.")
    if key.strip() != key or not key.isascii() or not key.isprintable():
        raise SetupError("WATCH_ADMIN_KEY needs printable ASCII without outer spaces.")
    if not 32 <= len(key) <= 200:
        raise SetupError("WATCH_ADMIN_KEY must have 32 to 200 characters.")
    if len(set(key)) < 12:
        raise SetupError("WATCH_ADMIN_KEY needs at least 12 distinct characters.")
    return key.encode()


class CloudVault:
    def __init__(self):
        self.path = ROOT / "authorization.fernet"
        raw = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"mini-terminal/railway/authorization/v1",
        ).derive(admin_secret())
        self.fernet = Fernet(base64.urlsafe_b64encode(raw))

    def get_password(self, service, account):
        if not self.path.exists():
            return None
        try:
            return self.fernet.decrypt(self.path.read_bytes()).decode()
        except (InvalidToken, UnicodeError):
            raise SetupError(
                "Cannot open the session. Restore the original WATCH_ADMIN_KEY."
            ) from None

    def set_password(self, service, account, data):
        with atomic(self.path) as output:
            output.write(self.fernet.encrypt(data.encode()).decode("ascii"))

    def delete_password(self, service, account):
        self.path.unlink(missing_ok=True)
