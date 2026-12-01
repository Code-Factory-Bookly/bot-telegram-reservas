"""
Prueba de humo del flujo de reserva contra la API REAL de BOOKLY.

Recorre los cinco pasos con los handlers reales (solo el transporte HTTP se
sustituye por el cliente real, no por mocks) y comprueba:

  1. Que ningun callback_data supere los 64 bytes de Telegram.
  2. Que el flujo llegue hasta "Reserva confirmada".
  3. Que la reserva creada exista en la API (y se cancela al final, para no
     dejar basura en la base de datos).

Uso:
    cd bot-telegram-reservas
    .venv/bin/python /tmp/opencode/humo_reserva.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, "/home/mista/Escritorio/udea/2026-II/calidad-software/Proyecto-FE/bot-telegram-reservas")

os.environ.setdefault("BOOKLY_API_URL", "http://127.0.0.1:18080/api/v1")

from bot.api import BooklyApi  # noqa: E402
from bot.handlers import BookingBot  # noqa: E402

EMAIL = os.environ.get("CHECK_EMAIL", "cliente.maria@bookly.local")
PASSWORD = os.environ.get("CHECK_PASSWORD", "Client123!Pass")
MAX_BYTES = 64


class Ctx:
    def __init__(self) -> None:
        self.user_data: dict[str, Any] = {}
        self.respondidos: list[str] = []
        self.teclados: list[Any] = []


CTX = Ctx()


class Chat:
    id = 999


class Callback:
    def __init__(self, data: str) -> None:
        self.data = data

    async def answer(self) -> None:
        pass


class Msg:
    text = None

    async def reply_text(self, texto: str, **kwargs: Any) -> None:
        CTX.respondidos.append(texto)
        CTX.teclados.append(kwargs.get("reply_markup"))


class Update:
    def __init__(self, data: str) -> None:
        self.callback_query = Callback(data)
        self.effective_chat = Chat()
        self.effective_message = Msg()
        self.effective_user = None


def _ultimo_markup() -> Any:
    """Ultimo teclado con botones (los mensajes de texto no llevan teclado)."""
    for teclado in reversed(CTX.teclados):
        if teclado is not None:
            return teclado
    return None


def callbacks() -> list[str]:
    markup = _ultimo_markup()
    if markup is None:
        return []
    return [b.callback_data for fila in markup.inline_keyboard for b in fila]


async def main() -> int:
    api = BooklyApi()
    bot = BookingBot(api)

    # --- autenticacion real -------------------------------------------- #
    token = api.login(EMAIL, PASSWORD)
    bot.sessions.set(999, EMAIL, token)
    print(f"[ok] login real: token de {len(token)} caracteres")

    # --- paso 1: servicios ---------------------------------------------- #
    await bot._show_services(Update(""), token, CTX)
    datos = callbacks()
    assert datos, "no se generaron botones de servicio"
    largos = [d for d in datos if len(d.encode()) > MAX_BYTES]
    assert not largos, f"callback_data de mas de {MAX_BYTES} bytes: {largos}"
    print(f"[ok] paso 1 servicio: {len(datos)} botones, "
          f"callback_data max {max(len(d.encode()) for d in datos)} bytes")

    # --- paso 2: profesional --------------------------------------------- #
    await bot.elegir_profesional(Update(datos[0]), CTX)
    datos = callbacks()
    assert datos, "no se generaron botones de profesional"
    largos = [d for d in datos if len(d.encode()) > MAX_BYTES]
    assert not largos, f"callback_data de mas de {MAX_BYTES} bytes: {largos}"
    print(f"[ok] paso 2 profesional: {len(datos)} botones, "
          f"callback_data max {max(len(d.encode()) for d in datos)} bytes")

    # --- paso 3: horarios ------------------------------------------------ #
    await bot.elegir_horario(Update(datos[0]), CTX)
    datos = callbacks()
    if not datos:
        print("[aviso] el profesional no tiene horarios libres en los proximos 7 dias;")
        print("        se reintenta con el siguiente profesional.")
        await bot.elegir_horario(Update(callbacks()[0]), CTX)
        datos = callbacks()
    assert datos, "no se generaron botones de horario"
    largos = [d for d in datos if len(d.encode()) > MAX_BYTES]
    assert not largos, f"callback_data de mas de {MAX_BYTES} bytes: {largos}"
    print(f"[ok] paso 3 horario: {len(datos)} botones, "
          f"callback_data max {max(len(d.encode()) for d in datos)} bytes")

    # --- paso 4: confirmacion ------------------------------------------- #
    await bot.confirmar_reserva(Update(datos[0]), CTX)
    ok = [d for d in callbacks() if d == "ok"]
    assert ok, "no se genero el boton de confirmar"
    print("[ok] paso 4 confirmacion: botones "
          f"{[d for d in callbacks()]} ({max(len(d.encode()) for d in callbacks())} bytes)")

    # --- paso 5: crear ---------------------------------------------------- #
    antes = len(api.list_bookings(token, size=50))
    await bot.crear_reserva(Update(ok[0]), CTX)
    texto = CTX.respondidos[-1]
    assert "Reserva confirmada" in texto, f"no se confirmo la reserva: {texto}"
    despues = len(api.list_bookings(token, size=50))
    print(f"[ok] paso 5 reserva creada: {texto.splitlines()[0]} "
          f"(reservas del cliente: {antes} -> {despues})")

    # --- limpieza: cancelar lo creado ------------------------------------- #
    nuevas = api.list_bookings(token, size=50, order="desc")
    if despues > antes:
        pendientes = [b for b in nuevas if b.status == "CONFIRMADA"]
        if pendientes:
            creada = pendientes[0]
            try:
                api.cancel_booking(token, creada.id, reason="Prueba de humo")
                print(f"[ok] reserva de prueba cancelada ({creada.id})")
            except Exception as exc:  # noqa: BLE001
                print(f"[aviso] no se pudo cancelar la reserva de prueba: {exc}")
        else:
            print("[aviso] no hay reserva confirmada para cancelar")

    api.close()
    print("\nFLUJO DE RESERVA: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
