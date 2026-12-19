from jose import jwt, JWTError
from datetime import datetime, timedelta
from fastapi import HTTPException
import hashlib
import hmac
import os
import secrets
from dotenv import load_dotenv

load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY", "clave_por_defecto_cambiar")
ALGORITHM  = os.getenv("ALGORITHM", "HS256")
EXPIRE_HOURS = int(os.getenv("TOKEN_EXPIRE_HOURS", 10))


def crear_token(driver_id: int, sindicato_id: int) -> str:
    payload = {
        "driver_id":    driver_id,
        "sindicato_id": sindicato_id,
        "exp": datetime.utcnow() + timedelta(hours=EXPIRE_HOURS)
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def verificar_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("driver_id") is None:
            raise HTTPException(status_code=401, detail="Token inválido")
        return payload
    except JWTError:
        raise HTTPException(status_code=401, detail="Token expirado o inválido")


def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_pin(pin: str, pin_hash: str | None) -> bool:
    if not pin:
        return False
    if not pin_hash:
        # Cuentas creadas antes de habilitar PIN usan PIN temporal 1234
        return hmac.compare_digest(pin, "1234")
    try:
        salt, expected_hex = pin_hash.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return hmac.compare_digest(dk.hex(), expected_hex)
