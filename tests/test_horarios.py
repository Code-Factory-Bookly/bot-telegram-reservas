"""
Pruebas del comando /horarios: consultar los horarios de una fecha concreta.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

import pytest

from bot.api import ApiError, DayAvailability, Professional, Service, Slot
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
    """API simulada con varios dias de disponibilidad."""

    def __init__(self, error: Optional[Exception] = None):
        self.error = error
        self.consultas: list[tuple[str, str]] = []

    def login(self, email: str, password: str) -> str:
        if self.error:
            raise self.error
        return "jwt-falso"

    def list_services(self) -> list[Service]:
        return [SERVICIO]

    def professionals_for_service(self, service_id: str) -> list[Professional]:
        return [PROFESIONAL]

    def availability(self, token, professional_id, service_id, from_date, to_date):
        if isinstance(from_date, str):
            from_date = datetime.fromisoformat(from_date).date()
        if isinstance(to_date, str):
            to_date = datetime.fromisoformat(to_date).date()
        self.consultas.append((from_date.isoformat(), to_date.isoformat()))

        if self.error:
            raise self.error

        dias = []
        for offset in range(3):
            dia = from_date + timedelta(days=offset)
            base = datetime(dia.year, dia.month, dia.day, 9, 0)
            dias.append(
                DayAvailability(
                    date=dia.isoformat(),
                    slots=[
                        Slot(start_time=base, end_time=base + timedelta(minutes=45)),
                        Slot(
                            start_time=base + timedelta(hours=1),
                            end_time=base + timedelta(hours=1, minutes=45),
                        ),
                    ],
                )
            )
        return dias


class ContextoFalso:
    def __init__(self) -> None:
        self.user_data: dict[str, Any] = {}
        self.respondidos: list[str] = []
        self.teclados: list[Any] = []


class MensajeFalso:
    text = ""

    async def reply_text(self, texto: str, **kwargs: Any) -> None:
        CTX.respondidos.append(texto)
        CTX.teclados.append(kwargs.get("reply_markup"))


class ChatFalso:
    id = 555


class UpdateMensaje:
    def __init__(self, texto: str) -> None:
        self.message = MensajeFalso()
        self.message.text = texto
        self.effective_message = self.message
        self.effective_chat = ChatFalso()
        self.effective_user = None


class CallbackFalso:
    def __init__(self, data: str) -> None:
        self.data = data

    async def answer(self) -> None:
        pass


class MensajeCallback:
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


def callbacks_del_ultimo() -> list[str]:
    markup = CTX.teclados[-1]
    if markup is None:
        return []
    return [b.callback_data for fila in markup.inline_keyboard for b in fila]


class TestComandoHorarios:
    @pytest.mark.asyncio
    async def test_sin_contexto_pide_el_flujo_de_reserva(self, bot: BookingBot) -> None:
        await bot.horarios(UpdateMensaje("/horarios"), CTX)

        texto = CTX.respondidos[-1]
        assert "/reservar" in texto

    @pytest.mark.asyncio
    async def test_lista_los_dias_con_horarios(self, bot: BookingBot) -> None:
        from bot.handlers import CLAVE_PROFESIONAL, CLAVE_SERVICIO

        CTX.user_data[CLAVE_SERVICIO] = SERVICIO.id
        CTX.user_data[CLAVE_PROFESIONAL] = PROFESIONAL.id

        await bot.horarios(UpdateMensaje("/horarios"), CTX)

        assert "Elige el dia" in CTX.respondidos[-1]
        botones = botones_del_ultimo()
        assert len(botones) == 3
        # Cada boton dice cuantos horarios hay ese dia.
        assert "horarios" in botones[0]

    @pytest.mark.asyncio
    async def test_una_fecha_concreta_muestra_sus_horarios(self, bot: BookingBot) -> None:
        from bot.handlers import CLAVE_PROFESIONAL, CLAVE_SERVICIO

        CTX.user_data[CLAVE_SERVICIO] = SERVICIO.id
        CTX.user_data[CLAVE_PROFESIONAL] = PROFESIONAL.id

        await bot.horarios(UpdateMensaje("/horarios 2026-12-08"), CTX)

        texto = CTX.respondidos[-1]
        assert "Horas libres" in texto
        # Las dos horas del dia.
        assert "09:00" in texto
        assert "10:00" in texto
        # Y se consulto solo ese dia.
        api = bot._api  # type: ignore[attr-defined]
        assert api.consultas[-1] == ("2026-12-08", "2026-12-08")

    @pytest.mark.asyncio
    async def test_acepta_la_fecha_con_barras(self, bot: BookingBot) -> None:
        from bot.handlers import CLAVE_PROFESIONAL, CLAVE_SERVICIO

        CTX.user_data[CLAVE_SERVICIO] = SERVICIO.id
        CTX.user_data[CLAVE_PROFESIONAL] = PROFESIONAL.id

        await bot.horarios(UpdateMensaje("/horarios 08/12"), CTX)

        assert "Horas libres" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_fecha_invalida_lo_explica(self, bot: BookingBot) -> None:
        from bot.handlers import CLAVE_PROFESIONAL, CLAVE_SERVICIO

        CTX.user_data[CLAVE_SERVICIO] = SERVICIO.id
        CTX.user_data[CLAVE_PROFESIONAL] = PROFESIONAL.id

        await bot.horarios(UpdateMensaje("/horarios manana"), CTX)

        assert "No entiendo la fecha" in CTX.respondidos[-1]
        assert "2026-12-08" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_sin_horarios_lo_dice(self) -> None:
        class SinHoras(BotFalso):
            def availability(self, *args, **kwargs):
                return []

        from bot.handlers import CLAVE_PROFESIONAL, CLAVE_SERVICIO

        CTX.user_data[CLAVE_SERVICIO] = SERVICIO.id
        CTX.user_data[CLAVE_PROFESIONAL] = PROFESIONAL.id
        bot = BookingBot(SinHoras())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")

        await bot.horarios(UpdateMensaje("/horarios 2026-12-08"), CTX)

        assert "no tiene horas libres" in CTX.respondidos[-1]
