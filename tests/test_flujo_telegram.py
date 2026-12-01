"""
Prueba de regresion del flujo de reserva contra las LIMITES DE TELEGRAM.

Telegram acepta como maximo 64 bytes en `callback_data` de un boton. Los ids del
backend son UUID de 36 caracteres, asi que empaquetarlos en el callback_data
("prof:<servicio>:<profesional>") lo deja en 78 bytes: Telegram rechaza el boton
con BUTTON_DATA_INVALID y el flujo se queda colgado justo despues de elegir el
servicio (el usuario pulsa y no pasa nada).

Estas pruebas comprueban:
  1. Que ningun callback_data supere los 64 bytes.
  2. Que el flujo recorre los cinco pasos hasta crear la reserva.
  3. Que un boton viejo o un estado perdido no rompan el bot con una excepcion
     (que es lo que hacia que el usuario se quedara sin respuesta).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

import pytest

from bot.api import ApiError, Booking, DayAvailability, Professional, Service, Slot
from bot.handlers import BookingBot

# Limite de Telegram para callback_data.
MAX_CALLBACK_BYTES = 64

# Ids con el tamano real del backend (UUID de 36 caracteres).
SERVICIO_ID = "26d7288f-ccd3-4d89-b7c3-bd5f7486cb4e"
PROFESIONAL_ID = "4dc9dda5-6c87-4aa9-845c-f98168a0a7ea"
SEGUNDO_PROFESIONAL_ID = "fb007068-7cc3-4a39-ac22-38e2033255fd"

SERVICIO = Service(id=SERVICIO_ID, name="Corte clásico", duration_minutes=45, price=85000.0)
SERVICIO_2 = Service(id="015adaeb-44bc-4a49-91d4-1532149a71fc", name="Alisado keratina",
                     duration_minutes=180, price=310000.0)
PROFESIONAL = Professional(id=PROFESIONAL_ID, full_name="Cristian Lopez")
PROFESIONAL_2 = Professional(id=SEGUNDO_PROFESIONAL_ID, full_name="Sofia Lopez")


class BotFalso:
    """API simulada con el catalogo, la agenda y la creacion de reservas."""

    def __init__(self) -> None:
        self.creadas: list[dict[str, Any]] = []

    def login(self, email: str, password: str) -> str:
        return "jwt-falso"

    def list_services(self) -> list[Service]:
        return [SERVICIO, SERVICIO_2]

    def professionals_for_service(self, service_id: str) -> list[Professional]:
        return [PROFESIONAL, PROFESIONAL_2]

    def availability(self, token, professional_id, service_id, from_date, to_date):
        # from_date/to_date pueden llegar como date o como texto ISO.
        if isinstance(from_date, str):
            from_date = datetime.fromisoformat(from_date).date()
        inicio = datetime(from_date.year, from_date.month, from_date.day, 9, 0)
        return [
            DayAvailability(
                date=from_date.isoformat(),
                slots=[
                    Slot(start_time=inicio, end_time=inicio + timedelta(minutes=45)),
                    Slot(start_time=inicio + timedelta(hours=1),
                         end_time=inicio + timedelta(hours=1, minutes=45)),
                ],
            )
        ]

    def create_booking(self, token, professional_id, service_id, start_time, end_time):
        self.creadas.append({
            "professional_id": professional_id,
            "service_id": service_id,
            "start_time": start_time,
            "end_time": end_time,
        })
        return {"id": "nueva-reserva", "status": "CONFIRMADA"}


class ContextoFalso:
    def __init__(self) -> None:
        self.user_data: dict[str, Any] = {}
        self.respondidos: list[str] = []
        self.teclados: list[Any] = []


class ChatFalso:
    id = 555


class CallbackFalso:
    def __init__(self, data: str) -> None:
        self.data = data
        self.respondido = False

    async def answer(self) -> None:
        self.respondido = True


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


def callbacks_del_ultimo() -> list[str]:
    markup = CTX.teclados[-1]
    if markup is None:
        return []
    return [b.callback_data for fila in markup.inline_keyboard for b in fila]


class TestLimiteDeCallbackData:
    """Ningun boton puede pasar los 64 bytes que acepta Telegram."""

    @pytest.mark.asyncio
    async def test_servicios(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)

        for data in callbacks_del_ultimo():
            assert len(data.encode()) <= MAX_CALLBACK_BYTES, (
                f"callback_data de {len(data.encode())} bytes: {data!r}"
            )

    @pytest.mark.asyncio
    async def test_profesionales(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback(callbacks_del_ultimo()[0]), CTX)

        for data in callbacks_del_ultimo():
            assert len(data.encode()) <= MAX_CALLBACK_BYTES, (
                f"callback_data de {len(data.encode())} bytes: {data!r}"
            )

    @pytest.mark.asyncio
    async def test_horarios(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.elegir_horario(UpdateCallback(callbacks_del_ultimo()[0]), CTX)

        for data in callbacks_del_ultimo():
            assert len(data.encode()) <= MAX_CALLBACK_BYTES, (
                f"callback_data de {len(data.encode())} bytes: {data!r}"
            )

    @pytest.mark.asyncio
    async def test_confirmacion(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.elegir_horario(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.confirmar_reserva(UpdateCallback(callbacks_del_ultimo()[0]), CTX)

        for data in callbacks_del_ultimo():
            assert len(data.encode()) <= MAX_CALLBACK_BYTES, (
                f"callback_data de {len(data.encode())} bytes: {data!r}"
            )


class TestFlujoCompleto:
    """El flujo tiene que llegar hasta la reserva creada."""

    @pytest.mark.asyncio
    async def test_recorre_los_cinco_pasos(self, bot: BookingBot) -> None:
        # 1. servicio
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        assert "Elige el servicio" in CTX.respondidos[-1]
        svc = callbacks_del_ultimo()[0]

        # 2. profesional
        await bot.elegir_profesional(UpdateCallback(svc), CTX)
        assert "Con que profesional" in CTX.respondidos[-1]
        prof = callbacks_del_ultimo()[0]

        # 3. dia
        await bot.elegir_horario(UpdateCallback(prof), CTX)
        assert "Elige el dia" in CTX.respondidos[-1]
        dia = callbacks_del_ultimo()[0]

        # 4. hora dentro del dia
        await bot.ver_horarios_del_dia(UpdateCallback(dia), CTX)
        assert "Horas libres" in CTX.respondidos[-1]
        slot = callbacks_del_ultimo()[0]

        # 5. confirmacion
        await bot.confirmar_reserva(UpdateCallback(slot), CTX)
        assert "Confirma la reserva" in CTX.respondidos[-1]
        ok = [d for d in callbacks_del_ultimo() if d.startswith("ok")]
        assert ok, "falta el boton de confirmar"

        # 6. reserva creada
        await bot.crear_reserva(UpdateCallback(ok[0]), CTX)
        assert "Reserva confirmada" in CTX.respondidos[-1]

        api = bot._api  # type: ignore[attr-defined]
        assert len(api.creadas) == 1
        creada = api.creadas[0]
        assert creada["service_id"] == SERVICIO_ID
        assert creada["professional_id"] == PROFESIONAL_ID
        assert creada["end_time"] - creada["start_time"] == timedelta(minutes=45)

    @pytest.mark.asyncio
    async def test_elige_el_servicio_que_el_usuario_pulso(self, bot: BookingBot) -> None:
        """El boton pulsado es el que manda: no el primero de la lista."""
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback(callbacks_del_ultimo()[1]), CTX)
        await bot.elegir_horario(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.ver_horarios_del_dia(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.confirmar_reserva(UpdateCallback(callbacks_del_ultimo()[0]), CTX)
        await bot.crear_reserva(
            UpdateCallback([d for d in callbacks_del_ultimo() if d.startswith("ok")][0]), CTX
        )

        creada = bot._api.creadas[0]  # type: ignore[attr-defined]
        assert creada["service_id"] == SERVICIO_2.id


class TestBotonesViejos:
    """Un boton de un flujo anterior no debe romper el bot."""

    @pytest.mark.asyncio
    async def test_callback_desconocido_no_revienta(self, bot: BookingBot) -> None:
        await bot.elegir_profesional(UpdateCallback("svc:999"), CTX)

        assert CTX.respondidos, "el bot debe responderle algo al usuario"
        assert "Reserva confirmada" not in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_callback_con_formato_raro_no_revienta(self, bot: BookingBot) -> None:
        await bot.elegir_horario(UpdateCallback("prof:basura"), CTX)

        assert CTX.respondidos, "el bot debe responderle algo al usuario"

    @pytest.mark.asyncio
    async def test_sin_estado_el_bot_explica_y_no_rompe(self, bot: BookingBot) -> None:
        """Boton de una conversacion anterior: el estado ya no esta."""
        await bot.elegir_horario(UpdateCallback("slot:0"), CTX)

        assert CTX.respondidos
        assert "Reserva confirmada" not in CTX.respondidos[-1]
