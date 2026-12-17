import json
import os
import urllib.request
import urllib.error


def get_bot_token() -> str:
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def _tg_call(method: str, payload: dict) -> dict | None:
    token = get_bot_token()
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def enviar_mensaje_telegram(chat_id: str, texto: str, reply_markup: dict | None = None):
    if not chat_id:
        return
    payload = {
        "chat_id": chat_id,
        "text": texto,
        "parse_mode": "HTML",
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    _tg_call("sendMessage", payload)


def responder_callback_telegram(callback_query_id: str, texto: str):
    _tg_call("answerCallbackQuery", {
        "callback_query_id": callback_query_id,
        "text": texto,
        "show_alert": False,
    })


def notificar_viaje_telegram(
    chat_id: str,
    ride_id: int,
    destino: str | None,
    passenger_phone: str,
    tarifa: float | None,
    app_url: str = "",
):
    if not chat_id or not get_bot_token():
        return
    texto = (
        f"🏍️ <b>¡NUEVO VIAJE ASIGNADO! (#{ride_id})</b>\n"
        f"📍 <b>Destino:</b> {destino or 'Sin especificar'}\n"
        f"📱 <b>Pasajero:</b> {passenger_phone}\n"
        f"💰 <b>Tarifa:</b> {tarifa or 5} Bs."
    )
    buttons = [
        [
            {"text": "✅ Aceptar viaje", "callback_data": f"accept:{ride_id}"},
            {"text": "❌ Rechazar", "callback_data": f"cancel:{ride_id}"},
        ]
    ]
    if app_url:
        buttons.append([{"text": "📱 Abrir panel conductor", "url": f"{app_url}/conductor"}])
    enviar_mensaje_telegram(chat_id, texto, {"inline_keyboard": buttons})
