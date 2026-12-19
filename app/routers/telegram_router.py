from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session
import os
import urllib.parse

from app.database import get_db
from app.models import Driver, Ride
from app.services.ride_service import update_ride_status
from app.websocket_manager import manager
from app.telegram_bot import enviar_mensaje_telegram, responder_callback_telegram

router = APIRouter(prefix="/telegram", tags=["Telegram"])


@router.post("/webhook")
async def telegram_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    update = await request.json()

    # 1) Mensajes de texto: /start <telefono> o solo <telefono> para vincular
    message = update.get("message")
    if message:
        chat_id = str(message.get("chat", {}).get("id", ""))
        text = (message.get("text") or "").strip()
        if not chat_id:
            return {"ok": True}

        telefono = ""
        if text.startswith("/start"):
            parts = text.split(maxsplit=1)
            if len(parts) == 2:
                telefono = parts[1].strip()
        elif text.isdigit() and len(text) >= 7:
            telefono = text

        if not telefono:
            enviar_mensaje_telegram(
                chat_id,
                "👋 Hola! Para recibir alertas de viajes, envía tu <b>número de teléfono</b> registrado (ej: <code>70000001</code>).",
            )
            return {"ok": True}

        driver = db.query(Driver).filter(Driver.telefono == telefono).first()
        if not driver:
            enviar_mensaje_telegram(
                chat_id,
                f"❌ No encontré ningún conductor con el teléfono <code>{telefono}</code>.",
            )
            return {"ok": True}

        driver.telegram_chat_id = chat_id
        db.commit()
        enviar_mensaje_telegram(
            chat_id,
            f"✅ ¡Listo, <b>{driver.nombre}</b>! Tu Telegram quedó vinculado.\n"
            f"Aquí recibirás alertas inmediatas cuando te asignen un viaje.",
        )
        return {"ok": True}

    # 2) Botones inline: accept:<ride_id> | cancel:<ride_id>
    callback = update.get("callback_query")
    if callback:
        cb_id = callback.get("id", "")
        chat_id = str(callback.get("message", {}).get("chat", {}).get("id", ""))
        data = callback.get("data", "")

        if ":" not in data:
            responder_callback_telegram(cb_id, "Acción inválida")
            return {"ok": True}

        action, ride_id_str = data.split(":", 1)
        if not ride_id_str.isdigit():
            responder_callback_telegram(cb_id, "Viaje inválido")
            return {"ok": True}

        ride_id = int(ride_id_str)
        ride = db.query(Ride).filter(Ride.id == ride_id).first()
        if not ride:
            responder_callback_telegram(cb_id, "Viaje no encontrado")
            return {"ok": True}

        driver = db.query(Driver).filter(Driver.id == ride.driver_id).first()
        if not driver or driver.telegram_chat_id != chat_id:
            responder_callback_telegram(cb_id, "Este viaje no te pertenece")
            return {"ok": True}

        if action == "accept":
            res = update_ride_status(db, ride_id, "ACEPTADO")
            if "error" in res:
                responder_callback_telegram(cb_id, res["error"])
                return {"ok": True}
            background_tasks.add_task(
                manager.broadcast_to_operators,
                {"event": "ride_accepted", "ride_id": ride_id, "driver_id": driver.id},
            )
            background_tasks.add_task(
                manager.send_to_passenger,
                ride_id,
                {"event": "ride_accepted", "ride_id": ride_id, "driver_id": driver.id},
            )
            background_tasks.add_task(
                manager.send_to_driver,
                driver.id,
                {"event": "ride_accepted", "ride_id": ride_id},
            )
            responder_callback_telegram(cb_id, "✅ Viaje aceptado")
            tel_limpio = "".join(c for c in (ride.passenger_phone or "") if c.isdigit())
            if len(tel_limpio) == 8:
                tel_limpio = f"591{tel_limpio}"
            wa_text = urllib.parse.quote(
                f"Hola, soy {driver.nombre} de MotoApolo (placa {driver.placa or 'moto'}). "
                f"Ya acepté tu viaje a {ride.destino or 'tu destino'}. ¿Dónde exactamente te recojo?"
            )
            wa_row = [{"text": "💬 WhatsApp al pasajero", "url": f"https://wa.me/{tel_limpio}?text={wa_text}"}] if tel_limpio else []
            keyboard = [
                [{"text": "🚀 Iniciar viaje", "callback_data": f"start:{ride_id}"}],
            ]
            if wa_row:
                keyboard.append(wa_row)
            keyboard.append([{"text": "❌ Cancelar viaje", "callback_data": f"cancel:{ride_id}"}])
            enviar_mensaje_telegram(
                chat_id,
                f"✅ <b>Viaje #{ride_id} ACEPTADO</b>\n"
                f"📍 Destino: {ride.destino or 'Sin especificar'}\n"
                f"📱 Pasajero: {ride.passenger_phone}",
                {"inline_keyboard": keyboard},
            )

        elif action == "start":
            res = update_ride_status(db, ride_id, "EN_VIAJE")
            if "error" in res:
                responder_callback_telegram(cb_id, res["error"])
                return {"ok": True}
            background_tasks.add_task(
                manager.broadcast_to_operators,
                {"event": "ride_started", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_passenger,
                ride_id,
                {"event": "ride_started", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_driver,
                driver.id,
                {"event": "ride_started", "ride_id": ride_id},
            )
            responder_callback_telegram(cb_id, "🚀 Viaje iniciado")
            enviar_mensaje_telegram(
                chat_id,
                f"🚀 <b>Viaje #{ride_id} EN CURSO</b>\n"
                f"📍 Destino: {ride.destino or 'Sin especificar'}",
                {
                    "inline_keyboard": [
                        [{"text": "🏁 Finalizar viaje", "callback_data": f"finish:{ride_id}"}],
                    ]
                },
            )

        elif action == "finish":
            res = update_ride_status(db, ride_id, "FINALIZADO")
            if "error" in res:
                responder_callback_telegram(cb_id, res["error"])
                return {"ok": True}
            driver.estado = "DISPONIBLE"
            db.commit()
            background_tasks.add_task(
                manager.broadcast_to_operators,
                {"event": "ride_finished", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_passenger,
                ride_id,
                {"event": "ride_finished", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_driver,
                driver.id,
                {"event": "ride_finished", "ride_id": ride_id},
            )
            responder_callback_telegram(cb_id, "🏁 Viaje finalizado")
            enviar_mensaje_telegram(
                chat_id,
                f"🏁 <b>Viaje #{ride_id} FINALIZADO</b> ({ride.tarifa or 5} Bs.).\n"
                f"Ya estás <b>DISPONIBLE</b> nuevamente.",
            )

        elif action == "cancel":
            if ride.status in ("FINALIZADO", "CANCELADO"):
                responder_callback_telegram(cb_id, f"Ya está {ride.status}")
                return {"ok": True}
            driver.estado = "DISPONIBLE"
            ride.status = "CANCELADO"
            db.commit()
            background_tasks.add_task(
                manager.broadcast_to_operators,
                {"event": "ride_cancelled", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_passenger,
                ride_id,
                {"event": "ride_cancelled", "ride_id": ride_id},
            )
            background_tasks.add_task(
                manager.send_to_driver,
                driver.id,
                {"event": "ride_cancelled", "ride_id": ride_id},
            )
            responder_callback_telegram(cb_id, "❌ Viaje rechazado")
            enviar_mensaje_telegram(chat_id, f"❌ Viaje #{ride_id} rechazado. Sigues DISPONIBLE.")

    return {"ok": True}
