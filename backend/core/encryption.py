import base64
import os
from cryptography.fernet import Fernet
from core.config import settings


def _get_fernet() -> Fernet:
    key = settings.ENCRYPTION_KEY
    if not key:
        # Generate a key based on SECRET_KEY for development
        import hashlib
        key_bytes = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
        key = base64.urlsafe_b64encode(key_bytes).decode()
    # Ensure it's valid Fernet key (32 url-safe base64 bytes)
    try:
        f = Fernet(key.encode() if isinstance(key, str) else key)
        return f
    except Exception:
        new_key = Fernet.generate_key()
        return Fernet(new_key)


def encrypt_password(password: str) -> str:
    f = _get_fernet()
    return f.encrypt(password.encode()).decode()


def decrypt_password(encrypted: str) -> str:
    # 空密文（如实例创建时密码留空）直接返回空字符串，
    # 否则 Fernet 会抛 InvalidToken，导致调用方误以为是密钥不一致。
    if not encrypted:
        return ""
    f = _get_fernet()
    return f.decrypt(encrypted.encode()).decode()
