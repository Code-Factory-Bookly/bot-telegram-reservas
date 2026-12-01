"""
Pruebas del flujo de reserva: catalogo, profesionales, horarios y creacion.

Igual que en test_conversation.py, el Update y el Context se simulan: se
comprueba la logica del bot sin salir a la red.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

import pytest

from bot.api import ApiError, Booking, DayAvailability, Professional, Service, Slot
from bot.handlers import BookingBot

SERVICIO = Service(
    id="26d7288f-ccd3-4d89-b7c3-bd5f7486cb4e",
    name="Corte clásico",
    duration_minutes=45,
    price=85000.0,
)

PROFESIONAL = Professional(
    id="4dc9dda5-6c87-4aa9-845c-f98168a0a7ea",
    full_name="Cristian Lopez",
)


class BotFalso:
    """API simulada con el catalogo, la agenda y la creacion de reservas."""

    def __init__(self, error: Optional[Exception] = None):
        self.error = error
        self.creadas: list[dict[str, Any]] = []
        self.canceldadas: list[tuple[str, Optional[str]]] = []

    def login(self, email: str, password: str) -> str:
        if self.error:
            raise self.error
        return "jwt-falso"

    def list_services(self) -> list[Service]:
        return [SERVICIO]

    def professionals_for_service(self, service_id: str) -> list[Professional]:
        return [PROFESIONAL]

    def availability(self, token, professional_id, service_id, from_date, to_date):
        inicio = datetime(from_date.year, from_date.month, from_date.day, 9, 0)
        return [
            DayAvailability(
                date=from_date.isoformat(),
                slots=[
                    Slot(
                        start_time=inicio,
                        end_time=inicio + timedelta(minutes=45),
                    ),
                    Slot(
                        start_time=inicio + timedelta(hours=1),
                        end_time=inicio + timedelta(hours=1, minutes=45),
                    ),
                ],
            )
        ]

    def create_booking(self, token, professional_id, service_id, start_time, end_time):
        self.creadas.append(
            {
                "professional_id": professional_id,
                "service_id": service_id,
                "start_time": start_time,
                "end_time": end_time,
            }
        )
        return {"id": "nueva-reserva", "status": "CONFIRMADA"}

    def cancel_booking(self, token, booking_id, reason=None):
        self.canceldadas.append((booking_id, reason))
        return {"status": "CANCELADA"}


class ContextoFalso:
    def __init__(self) -> None:
        self.user_data: dict[str, Any] = {}
        self.respondidos: list[str] = []
        self.teclados: list[Any] = []


class MensajeFalso:
    def __init__(self, texto: str) -> None:
        self.text = texto

    async def reply_text(self, texto: str, **kwargs: Any) -> None:
        CTX.respondidos.append(texto)
        CTX.teclados.append(kwargs.get("reply_markup"))


class ChatFalso:
    id = 555


class CallbackFalso:
    def __init__(self, data: str) -> None:
        self.data = data
        self.respondido = False

    async def answer(self) -> None:
        self.respondido = True


class MensajeCallback:
    """Mensaje que captura lo que el bot responde."""

    text = None

    async def reply_text(self, texto: str, **kwargs: Any) -> None:
        CTX.respondidos.append(texto)
        CTX.teclados.append(kwargs.get("reply_markup"))


class UpdateCallback:
    def __init__(self, data: str) -> None:
        self.callback_query = CallbackFalso(data)
        self.effective_chat = ChatFalso()
        self.effective_message = MensajeCallback()
        self.effective_user = None


CTX = ContextoFalso()


@pytest.fixture(autouse=True)
def limpio():
    CTX.respondidos = []
    CTX.teclados = []
    CTX.user_data = {}
    yield


@pytest.fixture
def bot():
    api = BotFalso()
    b = BookingBot(api)  # type: ignore[arg-type]
    b.sessions.set(555, "cliente@bookly.local", "jwt")
    b._api = api  # type: ignore[attr-defined]
    return b


def botones_del_ultimo() -> list[str]:
    markup = CTX.teclados[-1]
    if markup is None:
        return []
    return [b.text for fila in markup.inline_keyboard for b in fila]


class TestCatalogo:
    @pytest.mark.asyncio
    async def test_muestra_los_servicios(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt")

        texto = CTX.respondidos[-1]
        assert "Elige el servicio" in texto
        assert "Corte clásico" in texto
        assert "45 min" in texto
        assert "Corte clásico" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_sin_servicios_lo_dice(self) -> None:
        class SinServicios(BotFalso):
            def list_services(self):
                return []

        bot = BookingBot(SinServicios())  # type: ignore[arg-type]
        await bot._show_services(UpdateCallback(""), "jwt")

        assert "No hay servicios disponibles" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_error_del_catalogo_se_muestra(self) -> None:
        class ConError(BotFalso):
            def list_services(self):
                raise ApiError(500, "fallo")

        bot = BookingBot(ConError())  # type: ignore[arg-type]
        await bot._show_services(UpdateCallback(""), "jwt")

        assert "No pude leer el catalogo" in CTX.respondidos[-1]


class TestProfesionales:
    @pytest.mark.asyncio
    async def test_muestra_los_profesionales_del_servicio(self, bot: BookingBot) -> None:
        await bot.elegir_profesional(
            UpdateCallback(f"svc:{SERVICIO.id}"), CTX
        )

        assert "Con que profesional" in CTX.respondidos[-1]
        assert "Cristian Lopez" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_sin_profesionales_lo_dice(self) -> None:
        class SinProf(BotFalso):
            def professionals_for_service(self, service_id):
                return []

        bot = BookingBot(SinProf())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")
        await bot.elegir_profesional(UpdateCallback(f"svc:{SERVICIO.id}"), CTX)

        assert "todavia no tiene profesionales" in CTX.respondidos[-1]


class TestHorarios:
    @pytest.mark.asyncio
    async def test_muestra_horarios_con_dia_y_hora(self, bot: BookingBot) -> None:
        await bot.elegir_horario(
            UpdateCallback(f"prof:{SERVICIO.id}:{PROFESIONAL.id}"), CTX
        )

        texto = CTX.respondidos[-1]
        assert "Elige dia y hora" in texto
        botones = botones_del_ultimo()
        assert len(botones) == 2
        # El boton lleva dia y hora para que se entienda de un vistazo.
        assert "/" in botones[0] and ":" in botones[0]

    @pytest.mark.asyncio
    async def test_sin_horarios_lo_dice(self) -> None:
        class SinHoras(BotFalso):
            def availability(self, *args, **kwargs):
                return []

        bot = BookingBot(SinHoras())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")
        await bot.elegir_horario(
            UpdateCallback(f"prof:{SERVICIO.id}:{PROFESIONAL.id}"), CTX
        )

        assert "no tiene horarios libres" in CTX.respondidos[-1]


class TestConfirmacion:
    @pytest.mark.asyncio
    async def test_pide_confirmacion_con_el_detalle(self, bot: BookingBot) -> None:
        inicio = datetime.now() + timedelta(days=3)
        iso = inicio.strftime("%Y-%m-%dT%H:%M:%S")

        await bot.confirmar_reserva(
            UpdateCallback(f"slot:{SERVICIO.id}:{PROFESIONAL.id}:{iso}"), CTX
        )

        texto = CTX.respondidos[-1]
        assert "Confirma la reserva" in texto
        assert "Corte clásico" in texto
        assert "Cristian Lopez" in texto
        assert inicio.strftime("%d/%m/%Y") in texto
        assert "Confirmar" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_confirmar_crea_la_reserva(self, bot: BookingBot) -> None:
        inicio = datetime.now() + timedelta(days=3)
        iso = inicio.strftime("%Y-%m-%dT%H:%M:%S")

        await bot.crear_reserva(
            UpdateCallback(f"ok:{SERVICIO.id}:{PROFESIONAL.id}:{iso}"), CTX
        )

        api = bot._api  # type: ignore[attr-defined]
        assert len(api.creadas) == 1
        creada = api.creadas[0]
        assert creada["professional_id"] == PROFESIONAL.id
        assert creada["service_id"] == SERVICIO.id
        # La cita dura lo que dura el servicio.
        assert creada["end_time"] - creada["start_time"] == timedelta(
            minutes=SERVICIO.duration_minutes
        )
        assert "Reserva confirmada" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_error_al_crear_se_explica(self) -> None:
        class ConError(BotFalso):
            def create_booking(self, *args, **kwargs):
                raise ApiError(409, "El horario ya no esta disponible")

        bot = BookingBot(ConError())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")
        inicio = datetime.now() + timedelta(days=3)
        iso = inicio.strftime("%Y-%m-%dT%H:%M:%S")

        await bot.crear_reserva(
            UpdateCallback(f"ok:{SERVICIO.id}:{PROFESIONAL.id}:{iso}"), CTX
        )

        texto = CTX.respondidos[-1]
        assert "No pude crear la reserva" in texto
        assert "ya no esta disponible" in texto
