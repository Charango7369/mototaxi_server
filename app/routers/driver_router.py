from fastapi import APIRouter, Depends, BackgroundTasks, HTTPException, UploadFile, File, Form
from sqlalchemy import or_
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timedelta, timezone
import re
import shutil, uuid, os

from app.database import get_db
from app.models import Driver, Ride
from app.websocket_manager import manager
from app.auth import crear_token, hash_pin, verify_pin

router = APIRouter(prefix="/driver", tags=["Drivers"])

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FOTOS_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "static", "fotos"))
os.makedirs(FOTOS_DIR, exist_ok=True)


class DriverRegister(BaseModel):
    nombre: str
    telefono: str
    placa: Optional[str] = None
    sindicato_id: int
    pin: str = "1234"


class DriverLogin(BaseModel):
    telefono: str
    pin: str


def _validar_telefono_bo(telefono: str) -> str:
    tel = telefono.strip()
    if not re.fullmatch(r"[67]\d{7}", tel):
        raise HTTPException(
            status_code=400,
            detail="Número inválido: ingresa 8 dígitos de celular de Bolivia (empieza con 6 o 7)",
        )
    return tel


# ── RUTAS ESTÁTICAS PRIMERO (antes de /{driver_id}) ──────────────

@router.post("/register")
def register_driver(data: DriverRegister, db: Session = Depends(get_db)):
    tel = _validar_telefono_bo(data.telefono)
    if len(data.pin.strip()) < 4:
        raise HTTPException(status_code=400, detail="El PIN debe tener al menos 4 dígitos")
    if db.query(Driver).filter(Driver.telefono == tel).first():
        raise HTTPException(status_code=400, detail="Teléfono ya registrado")
    if data.placa and db.query(Driver).filter(Driver.placa == data.placa.strip().upper()).first():
        raise HTTPException(status_code=400, detail="Placa ya registrada")
    driver = Driver(
        nombre=data.nombre.strip(),
        telefono=tel,
        placa=data.placa.strip().upper() if data.placa else None,
        sindicato_id=data.sindicato_id,
        estado="DISPONIBLE",
        estado_registro="APROBADO",
        pin_hash=hash_pin(data.pin.strip()),
    )
    db.add(driver); db.commit(); db.refresh(driver)
    return {"status": "registered", "driver_id": driver.id,
            "token": crear_token(driver.id, data.sindicato_id)}


@router.post("/registro")
async def registro_conductor(
    nombre: str = Form(...), telefono: str = Form(...),
    placa: str = Form(...), sindicato_id: int = Form(...),
    pin: str = Form(...),
    foto: UploadFile = File(None), db: Session = Depends(get_db)
):
    tel = _validar_telefono_bo(telefono)
    placa_limpia = placa.strip().upper()
    pin_limpio = pin.strip()
    if len(pin_limpio) < 4:
        raise HTTPException(status_code=400, detail="El PIN debe tener al menos 4 dígitos")
    if db.query(Driver).filter(Driver.telefono == tel).first():
        raise HTTPException(status_code=400, detail="Teléfono ya registrado")
    if db.query(Driver).filter(Driver.placa == placa_limpia).first():
        raise HTTPException(status_code=400, detail="Placa ya registrada")
    foto_url = None
    if foto and foto.filename:
        ext = foto.filename.split(".")[-1].lower()
        nombre_archivo = f"{uuid.uuid4().hex}.{ext}"
        ruta = os.path.join(FOTOS_DIR, nombre_archivo)
        with open(ruta, "wb") as f:
            shutil.copyfileobj(foto.file, f)
        foto_url = f"/static/fotos/{nombre_archivo}"
    driver = Driver(
        nombre=nombre.strip(), telefono=tel, placa=placa_limpia,
        sindicato_id=sindicato_id, estado="INACTIVO",
        estado_registro="PENDIENTE", foto_url=foto_url,
        pin_hash=hash_pin(pin_limpio),
    )
    db.add(driver); db.commit(); db.refresh(driver)
    return {"status": "pendiente", "driver_id": driver.id,
            "mensaje": "Registro enviado. El operador debe aprobarlo."}


DRIVER_TTL_MINUTES = 5


def expirar_conductores_inactivos(db: Session, minutos: int = DRIVER_TTL_MINUTES):
    limite = datetime.now(timezone.utc) - timedelta(minutes=minutos)
    expirados = db.query(Driver).filter(
        Driver.estado == "DISPONIBLE",
        or_(Driver.last_seen.is_(None), Driver.last_seen < limite),
    ).all()
    if expirados:
        for d in expirados:
            d.estado = "INACTIVO"
        db.commit()


@router.post("/login")
def login_driver(data: DriverLogin, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.telefono == data.telefono.strip()).first()
    if not driver or not verify_pin(data.pin.strip(), driver.pin_hash):
        raise HTTPException(status_code=401, detail="Teléfono o PIN incorrecto")
    if driver.estado_registro == "PENDIENTE":
        raise HTTPException(status_code=403, detail="Tu registro está pendiente de aprobación")
    if driver.estado_registro == "RECHAZADO":
        raise HTTPException(status_code=403, detail="Tu registro fue rechazado. Contacta a tu sindicato")
    driver.last_seen = datetime.now(timezone.utc)
    if driver.estado == "INACTIVO":
        driver.estado = "DISPONIBLE"
    db.commit()
    return {"status": "ok", "driver_id": driver.id, "nombre": driver.nombre,
            "sindicato_id": driver.sindicato_id,
            "token": crear_token(driver.id, driver.sindicato_id)}


@router.post("/location")
def update_location(
    driver_id: int, lat: float, lon: float,
    background_tasks: BackgroundTasks, db: Session = Depends(get_db)
):
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    driver.lat = lat
    driver.lon = lon
    driver.last_seen = datetime.now(timezone.utc)
    if driver.estado == "INACTIVO" and driver.estado_registro == "APROBADO":
        driver.estado = "DISPONIBLE"
    db.commit()
    background_tasks.add_task(manager.broadcast_to_operators, {
        "driver_id":    driver_id,
        "nombre":       driver.nombre,
        "placa":        driver.placa,
        "sindicato_id": driver.sindicato_id,
        "estado":       driver.estado,
        "lat":          lat,
        "lon":          lon
    })
    return {"status": "updated", "driver_id": driver_id}


@router.get("/lista/pendientes")
def conductores_pendientes(sindicato_id: int = None, db: Session = Depends(get_db)):
    q = db.query(Driver).filter(Driver.estado_registro == "PENDIENTE")
    if sindicato_id:
        q = q.filter(Driver.sindicato_id == sindicato_id)
    return [{"driver_id": d.id, "nombre": d.nombre, "telefono": d.telefono,
             "placa": d.placa, "sindicato_id": d.sindicato_id,
             "foto_url": d.foto_url, "estado_registro": d.estado_registro}
            for d in q.all()]


@router.get("/lista/todos")
def todos_conductores(sindicato_id: int = None, db: Session = Depends(get_db)):
    expirar_conductores_inactivos(db)
    q = db.query(Driver)
    if sindicato_id:
        q = q.filter(Driver.sindicato_id == sindicato_id)
    return [{"driver_id": d.id, "nombre": d.nombre, "telefono": d.telefono,
             "placa": d.placa, "sindicato_id": d.sindicato_id,
             "estado": d.estado, "estado_registro": d.estado_registro,
             "foto_url": d.foto_url, "lat": d.lat, "lon": d.lon,
             "last_seen": d.last_seen.isoformat() if d.last_seen else None}
            for d in q.all()]


@router.post("/aprobar/{driver_id}")
def aprobar_conductor(driver_id: int, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    driver.estado_registro = "APROBADO"
    driver.estado = "DISPONIBLE"
    db.commit()
    return {"status": "aprobado", "driver_id": driver_id, "nombre": driver.nombre}


@router.post("/rechazar/{driver_id}")
def rechazar_conductor(driver_id: int, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    driver.estado_registro = "RECHAZADO"
    driver.estado = "INACTIVO"
    db.commit()
    return {"status": "rechazado", "driver_id": driver_id}


@router.post("/disponible/{driver_id}")
def set_disponible(driver_id: int, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    driver.estado = "DISPONIBLE"
    db.commit()
    return {"status": "DISPONIBLE", "driver_id": driver_id}


# ── RUTAS DINÁMICAS AL FINAL ──────────────────────────────────────

@router.get("/estado/{telefono}")
def estado_registro(telefono: str, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.telefono == telefono).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    mensajes = {
        "PENDIENTE": "Registro pendiente de aprobacion por el operador.",
        "APROBADO":  "Registro aprobado. Ya puedes recibir viajes.",
        "RECHAZADO": "Registro rechazado. Contacta al operador de tu sindicato."
    }
    return {
        "driver_id":       driver.id,
        "nombre":          driver.nombre,
        "estado_registro": driver.estado_registro,
        "estado":          driver.estado,
        "mensaje":         mensajes.get(driver.estado_registro, "Estado desconocido")
    }


@router.get("/{driver_id}")
def get_driver(driver_id: int, db: Session = Depends(get_db)):
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Conductor no encontrado")
    return {"driver_id": driver.id, "nombre": driver.nombre, "placa": driver.placa,
            "sindicato_id": driver.sindicato_id, "estado": driver.estado,
            "estado_registro": driver.estado_registro,
            "foto_url": driver.foto_url, "lat": driver.lat, "lon": driver.lon}


@router.get("/{driver_id}/rides")
def get_driver_rides(driver_id: int, db: Session = Depends(get_db)):
    rides = db.query(Ride).filter(
        Ride.driver_id == driver_id, Ride.status == "ASIGNADO").all()
    return [{"ride_id": r.id, "origin_lat": r.origin_lat, "origin_lon": r.origin_lon,
             "destino": r.destino, "tarifa": r.tarifa,
             "passenger_phone": r.passenger_phone, "status": r.status}
            for r in rides]


@router.get("/{driver_id}/active-ride")
def get_driver_active_ride(driver_id: int, db: Session = Depends(get_db)):
    ride = (
        db.query(Ride)
        .filter(
            Ride.driver_id == driver_id,
            Ride.status.in_(["ASIGNADO", "ACEPTADO", "EN_VIAJE"]),
        )
        .order_by(Ride.created_at.desc())
        .first()
    )
    if not ride:
        return {"active": False}
    return {
        "active": True,
        "ride_id": ride.id,
        "origin_lat": ride.origin_lat,
        "origin_lon": ride.origin_lon,
        "destino": ride.destino,
        "tarifa": ride.tarifa,
        "passenger_phone": ride.passenger_phone,
        "status": ride.status,
    }


@router.get("/{driver_id}/historial")
def historial_conductor(driver_id: int, limit: int = 20, db: Session = Depends(get_db)):
    from app.models import Ride
    rides = db.query(Ride).filter(
        Ride.driver_id == driver_id
    ).order_by(Ride.created_at.desc()).limit(limit).all()
    return [
        {
            "ride_id":    r.id,
            "destino":    r.destino,
            "tarifa":     r.tarifa,
            "status":     r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rides
    ]
