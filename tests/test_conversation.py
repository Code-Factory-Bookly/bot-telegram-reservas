"""
Prueba de la conversacion del bot con Updates simulados.

Se exercised los handlers tal como los invoca python-telegram-bot, pero sin
salir a la red: el Update y el Context se construyen a mano y el bot responde
con un objeto que registra lo que habria enviado a Telegram.

 Asi se puede comprobar el flujo completo (autenticarse, listar, cancelar)
sin depender de un chat real ni del transporte de Telegram.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

import pytest

from bot.api import BooklyApi, Booking
from telegram.ext import ConversationHandler

from bot.handlers import ESPERANDO_CONTRASENA, ESPERANDO_CORREO, BookingBot

RESERVA = {
    "id": "11111111-1111-4111-8111-111111111111",
    "customerId": "22222222-2222-4222-8222-222222222222",
    "professionalId": "33333333-3333-4333-8333-333333333333",
    "serviceId": "44444444-4444-4444-8444-444444444444",
    "serviceName": "Corte clásico",
    "professionalName": "Cristian Lopez",
    "startTime": "2026-12-20T08:00:00",
    "endTime": "2026-12-20T08:45:00",
    "status": "CONFIRMADA",
    "priceAtBooking": 85000.0,
    "cancellationReason": None,
}

FUTURO = (datetime.now() + timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%S")


class BotFalso:
    """API que responde lo que el test necesita y registra las llamadas."""

    def __init__(self, error: Optional[Exception] = None):
        self.error = error
        self.canceladas: list[tuple[str, Optional[str]]] = []
        self.consultas: list[dict[str, Any]] = []

    def login(self, email: str, password: str) -> str:
        if self.error:
            raise self.error
        return "jwt-falso"

    def list_bookings(self, token: str, **kwargs: Any) -> list[Booking]:
        self.consultas.append(kwargs)
        return [
            Booking(
                id=RESERVA["id"],
                start_time=datetime(2026, 12, 20, 8, 0),
                end_time=datetime(2026, 12, 20, 8, 45),
                status="CONFIRMADA",
                service_name="Corte clásico",
                professional_name="Cristian Lopez",
                price=85000.0,
            )
        ]

    def cancel_booking(self, token: str, booking_id: str, reason: Optional[str] = None):
        self.canceladas.append((booking_id, reason))
        return {
            "bookingId": booking_id,
            "status": "CANCELADA",
            "cancelledAt": "2026-12-01T10:00:00",
            "cancellationReason": reason,
        }


class ContextoFalso:
    """Context minimo con user_data."""

    def __init__(self) -> None:
        self.user_data: dict[str, Any] = {}
        self.respondidos: list[str] = []


class MensajeFalso:
    def __init__(self, texto: str) -> None:
        self.text = texto

    async def reply_text(self, texto: str, **kwargs: Any) -> None:
        CTX.respondidos.append(texto)


class ChatFalso:
    id = 555


class UpdateFalso:
    def __init__(self, texto: str) -> None:
        self.message = MensajeFalso(texto)
        self.effective_message = self.message
        self.effective_chat = ChatFalso()
        self.effective_user = None
        self.callback_query = None


CTX = ContextoFalso()


@pytest.fixture(autouse=True)
def contexto_limpio():
    CTX.respondidos = []
    CTX.user_data = {}
    yield


async def probar(bot: BookingBot, texto: str) -> int:
    """Ejecuta un handler como si fuera un mensaje del usuario."""
    update = UpdateFalso(texto)
    return await bot.pedir_correo(update, CTX) if False else await _dispatch(bot, update)


async def _dispatch(bot: BookingBot, update: UpdateFalso) -> int:
    """Replica el orden de los handlers: primero se prueba el comando."""
    texto = update.message.text or ""
    if texto == "/reservas":
        return await bot.bookings(update, CTX)
    if texto == "/cancelar":
        return await bot.cancel(update, CTX)
    if texto == "/start":
        return await bot.start(update, CTX)
    if texto == "/salir":
        return await bot.logout(update, CTX)
    if "email" in CTX.user_data:
        return await bot.pedir_contrasena(update, CTX)
    return await bot.pedir_correo(update, CTX)


class TestFlujoDeAutenticacion:
    @pytest.mark.asyncio
    async def test_pide_correo_cuando_no_hay_sesion(self) -> None:
        bot = BookingBot(BotFalso())  # type: ignore[arg-type]

        estado = await _dispatch(bot, UpdateFalso("/reservas"))

        assert estado == ESPERANDO_CORREO
        assert "correo" in CTX.respondidos[0].lower()

    @pytest.mark.asyncio
    async def test_correo_invalido_pide_otra_vez(self) -> None:
        bot = BookingBot(BotFalso())  # type: ignore[arg-type]

        estado = await bot.pedir_correo(UpdateFalso("no-es-correo"), CTX)

        assert estado == ESPERANDO_CORREO
        assert "no parece valido" in CTX.respondidos[0]

    @pytest.mark.asyncio
    async def test_correo_valido_pide_contrasena(self) -> None:
        bot = BookingBot(BotFalso())  # type: ignore[arg-type]

        estado = await bot.pedir_correo(UpdateFalso("cliente@bookly.local"), CTX)

        assert estado == ESPERANDO_CONTRASENA
        assert CTX.user_data["email"] == "cliente@bookly.local"
        assert "contrasena" in CTX.respondidos[0].lower()

    @pytest.mark.asyncio
    async def test_contrasena_incorrecta_reintenta(self) -> None:
        from bot.api import AuthError

        api = BotFalso(
            error=AuthError(401, "El correo o la contraseña son incorrectos", "INVALID_CREDENTIALS")
        )
        bot = BookingBot(api)  # type: ignore[arg-type]
        CTX.user_data["email"] = "cliente@bookly.local"

        estado = await bot.pedir_contrasena(UpdateFalso("mala"), CTX)

        assert estado == ESPERANDO_CONTRASENA
        assert "no coinciden" in CTX.respondidos[0]

    @pytest.mark.asyncio
    async def test_contrasena_correcta_abre_sesion_y_muestra_citas(self) -> None:
        api = BotFalso()
        bot = BookingBot(api)  # type: ignore[arg-type]
        CTX.user_data["email"] = "cliente@bookly.local"
        CTX.user_data["accion"] = "reservas"

        estado = await bot.pedir_contrasena(UpdateFalso("Client123!Pass"), CTX)

        # La conversacion de autenticacion se cierra: ya hay sesion.
        assert estado == ConversationHandler.END
        assert bot.sessions.get(555) is not None
        assert "proximas citas" in CTX.respondidos[-1].lower()

    @pytest.mark.asyncio
    async def test_cerrar_sesion(self) -> None:
        api = BotFalso()
        bot = BookingBot(api)  # type: ignore[arg-type]
        await bot.bookings(UpdateFalso("/reservas"), CTX)
        await bot.pedir_correo(UpdateFalso("cliente@bookly.local"), CTX)
        await bot.pedir_contrasena(UpdateFalso("Client123!Pass"), CTX)
        assert bot.sessions.get(555) is not None

        await bot.logout(UpdateFalso("/salir"), CTX)

        assert bot.sessions.get(555) is None
        assert "sesion cerrada" in CTX.respondidos[-1].lower()


class TestListado:
    @pytest.mark.asyncio
    async def test_lista_las_proximas_citas(self) -> None:
        api = BotFalso()
        bot = BookingBot(api)  # type: ignore[arg-type]
        bot.sessions.set(555, "cliente@bookly.local", "jwt")

        await bot.bookings(UpdateFalso("/reservas"), CTX)

        texto = CTX.respondidos[-1]
        assert "Corte clásico" in texto
        assert "Cristian Lopez" in texto
        # Solo pide las futuras.
        assert api.consultas[-1]["from_datetime"] is not None  # type: ignore[index]

    @pytest.mark.asyncio
    async def test_sin_reservas_lo_dice(self) -> None:
        class SinReservas(BotFalso):
            def list_bookings(self, token: str, **kwargs: Any):
                return []

        bot = BookingBot(SinReservas())  # type: ignore[arg-type]
        bot.sessions.set(555, "cliente@bookly.local", "jwt")

        await bot.bookings(UpdateFalso("/reservas"), CTX)

        assert "No tenes reservas futuras" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_error_de_la_api_se_muestra(self) -> None:
        from bot.api import ApiError

        class ConError(BotFalso):
            def list_bookings(self, token: str, **kwargs: Any):
                raise ApiError(500, "El servidor fallo")

        bot = BookingBot(ConError())  # type: ignore[arg-type]
        bot.sessions.set(555, "cliente@bookly.local", "jwt")

        await bot.bookings(UpdateFalso("/reservas"), CTX)

        assert "No pude leer tus reservas" in CTX.respondidos[-1]
        assert "El servidor fallo" in CTX.respondidos[-1]


class TestCancelacion:
    @pytest.mark.asyncio
    async def test_muestra_botones_para_las_citas_cancelables(self) -> None:
        api = BotFalso()
        bot = BookingBot(api)  # type: ignore[arg-type]
        bot.sessions.set(555, "cliente@bookly.local", "jwt")

        await bot.cancel(UpdateFalso("/cancelar"), CTX)

        texto = CTX.respondidos[-1]
        assert "Corte clásico" in texto
        # Pide solo las confirmadas.
        assert api.consultas[-1]["status"] == "CONFIRMADA"  # type: ignore[index]

    @pytest.mark.asyncio
    async def test_avisa_si_falta_antelacion(self) -> None:
        class ProntoASer(BotFalso):
            def list_bookings(self, token: str, **kwargs: Any):
                # Una cita dentro de una hora: no se puede cancelar.
                return [
                    Booking(
                        id=RESERVA["id"],
                        start_time=datetime.now() + timedelta(minutes=30),
                        end_time=datetime.now() + timedelta(minutes=75),
                        status="CONFIRMADA",
                        service_name="Corte clásico",
                        professional_name="Cristian Lopez",
                        price=85000.0,
                    )
                ]

        bot = BookingBot(ProntoASer())  # type: ignore[arg-type]
        bot.sessions.set(555, "cliente@bookly.local", "jwt")

        await bot.cancel(UpdateFalso("/cancelar"), CTX)

        texto = "\n".join(CTX.respondidos)
        assert "falta menos de 2 horas" in texto
        assert "Ninguna se puede cancelar" in texto
