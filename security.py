# -*- coding: utf-8 -*-
"""Безопасность: шифрование, проверка ролей, журналирование действий."""
from functools import wraps

from cryptography.fernet import Fernet, InvalidToken
from flask import abort
from flask_login import current_user

from config import FERNET_KEY_PATH
from models import AuditLog, db


# ---------- Шифрование Fernet (AES-128-CBC + HMAC-SHA256) ----------
def _fernet() -> Fernet:
    if not FERNET_KEY_PATH.exists():
        FERNET_KEY_PATH.write_bytes(Fernet.generate_key())
    return Fernet(FERNET_KEY_PATH.read_bytes())


def encrypt_text(text: str) -> str:
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii") if text else None


def decrypt_text(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return "(не удалось расшифровать)"


def encrypt_bytes(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt_bytes(data: bytes) -> bytes:
    return _fernet().decrypt(data)


# ---------- Разграничение доступа ----------
def role_required(*roles):
    """Декоратор маршрута: доступ только пользователям с перечисленными ролями."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapper
    return decorator


# ---------- Журнал ----------
def log_action(action: str, entity: str = None, entity_id: int = None, details: str = None, user_id=None,
               commit: bool = True):
    """Записывает действие в журнал audit_log: кто, когда, что сделал."""
    if user_id is None and current_user and getattr(current_user, "is_authenticated", False):
        user_id = current_user.id
    db.session.add(AuditLog(user_id=user_id, action=action, entity=entity, entity_id=entity_id,
                            details=(details or "")[:2000]))
    if commit:
        db.session.commit()
