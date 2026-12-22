import datetime as dt
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from .config import get_settings

_ph = PasswordHasher()


def hash_password(p: str) -> str:
    return _ph.hash(p)


def verify_password(p: str, h: str) -> bool:
    try:
        return _ph.verify(h, p)
    except (VerifyMismatchError, InvalidHashError):
        return False


def make_token(user_id: int, kind: str) -> str:
    s = get_settings()
    ttl = dt.timedelta(minutes=s.access_ttl_min) if kind == "access" else dt.timedelta(days=s.refresh_ttl_days)
    now = dt.datetime.now(dt.timezone.utc)
    return jwt.encode({"sub": str(user_id), "typ": kind, "iat": now, "exp": now + ttl}, s.secret_key, "HS256")


def read_token(token: str, kind: str) -> int:
    data = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    if data.get("typ") != kind:
        raise jwt.InvalidTokenError("wrong token type")
    return int(data["sub"])
