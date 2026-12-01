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
        self.tokens: list[str] = []

    def login(self, email: str, password: str) -> str:
        if self.error:
            raise self.error
        return "jwt-falso"

    def login(self, email: str, password: str) -> str:
        if self.error:
            raise self.error
        return "jwt-falso"

    def list_services(self) -> list[Service]:
        return [SERVICIO]

    def professionals_for_service(self, service_id: str) -> list[Professional]:
        return [PROFESIONAL]

    def availability(self, token, professional_id, service_id, from_date, to_date):
        # from_date/to_date pueden llegar como date o como texto ISO.
        if isinstance(from_date, str):
            from_date = datetime.fromisoformat(from_date).date()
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
        self.tokens.append(token)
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


def callbacks_del_ultimo() -> list[str]:
    """Los callback_data de los botones del ultimo mensaje.

    El texto del boton es lo que ve el usuario ("01/12 · 2 horarios"); para
    pulsar hay que mandar el callback_data ("dia:0").
    """
    markup = CTX.teclados[-1]
    if markup is None:
        return []
    return [b.callback_data for fila in markup.inline_keyboard for b in fila]


def callbacks_del_ultimo() -> list[str]:
    markup = CTX.teclados[-1]
    if markup is None:
        return []
    return [b.callback_data for fila in markup.inline_keyboard for b in fila]


async def elegir_servicio(bot: BookingBot, indice: int = 0) -> None:
    """Primer paso: elige un servicio del catalogo."""
    await bot._show_services(UpdateCallback(""), "jwt", CTX)
    await bot.elegir_profesional(UpdateCallback(f"svc:{indice}"), CTX)


async def elegir_profesional(bot: BookingBot, indice: int = 0) -> None:
    """Segundo paso: elige un profesional."""
    await elegir_servicio(bot)
    await bot.elegir_horario(UpdateCallback(f"prof:{indice}"), CTX)


async def elegir_dia(bot: BookingBot) -> None:
    """Llega hasta la pantalla de elegir dia.

    `elegir_profesional` ya termina en esa pantalla: elige el servicio, el
    profesional y lista los dias con horas libres.
    """
    await elegir_profesional(bot)


async def elegir_horario(bot: BookingBot, indice: int = 0) -> None:
    """Elige el dia y luego la hora, y llega a la confirmacion."""
    await elegir_dia(bot)
    await bot.ver_horarios_del_dia(
        UpdateCallback(callbacks_del_ultimo()[0]), CTX
    )
    await bot.confirmar_reserva(
        UpdateCallback(callbacks_del_ultimo()[indice]), CTX
    )


class TestCatalogo:
    @pytest.mark.asyncio
    async def test_muestra_los_servicios(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)

        texto = CTX.respondidos[-1]
        assert "Elige el servicio" in texto
        assert "Corte clásico" in texto
        assert "45 min" in texto
        assert "Corte clásico" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_el_callback_del_servicio_cabe_en_telegram(self, bot: BookingBot) -> None:
        await bot._show_services(UpdateCallback(""), "jwt", CTX)

        for data in callbacks_del_ultimo():
            assert len(data.encode()) <= 64, data

    @pytest.mark.asyncio
    async def test_sin_servicios_lo_dice(self) -> None:
        class SinServicios(BotFalso):
            def list_services(self):
                return []

        bot = BookingBot(SinServicios())  # type: ignore[arg-type]
        await bot._show_services(UpdateCallback(""), "jwt", CTX)

        assert "No hay servicios disponibles" in CTX.respondidos[-1]

    @pytest.mark.asyncio
    async def test_error_del_catalogo_se_muestra(self) -> None:
        class ConError(BotFalso):
            def list_services(self):
                raise ApiError(500, "fallo")

        bot = BookingBot(ConError())  # type: ignore[arg-type]
        await bot._show_services(UpdateCallback(""), "jwt", CTX)

        assert "No pude leer el catalogo" in CTX.respondidos[-1]


class TestProfesionales:
    @pytest.mark.asyncio
    async def test_muestra_los_profesionales_del_servicio(self, bot: BookingBot) -> None:
        await elegir_servicio(bot)

        assert "Con que profesional" in CTX.respondidos[-1]
        assert "Cristian Lopez" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_sin_profesionales_lo_dice(self) -> None:
        class SinProf(BotFalso):
            def professionals_for_service(self, service_id):
                return []

        bot = BookingBot(SinProf())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback("svc:0"), CTX)

        assert "todavia no tiene profesionales" in CTX.respondidos[-1]


class TestHorarios:
    @pytest.mark.asyncio
    async def test_muestra_los_dias_con_horarios(self, bot: BookingBot) -> None:
        await elegir_profesional(bot)

        texto = CTX.respondidos[-1]
        assert "Elige el dia" in texto
        botones = botones_del_ultimo()
        # Un boton por dia, con la cantidad de horas libres.
        assert len(botones) == 1
        assert "horarios" in botones[0]

    @pytest.mark.asyncio
    async def test_muestra_las_horas_del_dia_elegido(self, bot: BookingBot) -> None:
        await elegir_dia(bot)
        dia = callbacks_del_ultimo()[0]

        await bot.ver_horarios_del_dia(UpdateCallback(dia), CTX)

        texto = CTX.respondidos[-1]
        assert "Horas libres" in texto
        # Los dos horarios del dia mas el boton de volver.
        botones = botones_del_ultimo()
        assert len(botones) == 3
        assert ":" in botones[0]
        assert "Otro dia" in botones[-1]

    @pytest.mark.asyncio
    async def test_sin_horarios_lo_dice(self) -> None:
        class SinHoras(BotFalso):
            def availability(self, *args, **kwargs):
                return []

        bot = BookingBot(SinHoras())  # type: ignore[arg-type]
        bot.sessions.set(555, "c@bookly.local", "jwt")
        await bot._show_services(UpdateCallback(""), "jwt", CTX)
        await bot.elegir_profesional(UpdateCallback("svc:0"), CTX)
        await bot.elegir_horario(UpdateCallback("prof:0"), CTX)

        assert "no tiene horarios libres" in CTX.respondidos[-1]


class TestConfirmacion:
    @pytest.mark.asyncio
    async def test_pide_confirmacion_con_el_detalle(self, bot: BookingBot) -> None:
        await elegir_horario(bot)

        texto = CTX.respondidos[-1]
        assert "Confirma la reserva" in texto
        assert "Corte clásico" in texto
        assert "Cristian Lopez" in texto
        assert "Confirmar" in botones_del_ultimo()

    @pytest.mark.asyncio
    async def test_confirmar_crea_la_reserva(self, bot: BookingBot) -> None:
        await elegir_horario(bot)

        await bot.crear_reserva(UpdateCallback("ok"), CTX)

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
        await elegir_horario(bot)

        await bot.crear_reserva(UpdateCallback("ok"), CTX)

        texto = CTX.respondidos[-1]
        assert "No pude crear la reserva" in texto
        assert "ya no esta disponible" in texto


class TestTokenEnLasPeticiones:
    """El bot debe mandar el token, no el objeto de sesion.

    Mandar el objeto entero producia un encabezado "Bearer Session(...)" y el
    backend respondia 401: el usuario no podia ni ver ni cancelar sus citas.
    """

    @pytest.mark.asyncio
    async def test_cancelar_manda_el_token_y_no_la_sesion(self, bot: BookingBot) -> None:
        await bot.cancel_button(
            UpdateCallback("cancelar:11111111-1111-4111-8111-111111111111"), CTX
        )

        api = bot._api  # type: ignore[attr-defined]
        assert api.tokens == ["jwt"]
        assert all(isinstance(t, str) for t in api.tokens)

    @pytest.mark.asyncio
    async def test_sin_sesion_avisa_y_no_llama_a_la_api(self, bot: BookingBot) -> None:
        bot.sessions.clear(555)

        await bot.cancel_button(
            UpdateCallback("cancelar:11111111-1111-4111-8111-111111111111"), CTX
        )

        api = bot._api  # type: ignore[attr-defined]
        assert api.canceldadas == []
        assert "sesion expiro" in CTX.respondidos[-1].lower()


class TestHandlersConPatron:
    """Cada boton debe tener su propio handler.

    Un handler sin patron capturaba los botones de servicio y profesional y
    los tomaba por una reserva, disparando cancelaciones que no eran.
    """

    def test_el_handler_de_cancelar_solo_acepta_su_prefijo(self) -> None:
        from telegram.ext import CallbackQueryHandler

        from bot.handlers import build_application

        api = BotFalso()
        app, _ = build_application("token-falso", api)  # type: ignore[arg-type]

        patrones = {}
        for handler in app.handlers[0]:
            if isinstance(handler, CallbackQueryHandler):
                patrones[str(handler.pattern)] = handler

        # python-telegram-bot compila el patron: se comparan los regex.
        import re as _re

        # Cada boton tiene su propio prefijo y ninguno se captura sin filtro.
        for prefijo in ("^svc:", "^prof:", "^slot:", "^ok:", "^cancelar:"):
            assert any(
                p.pattern is not None and p.pattern.pattern == prefijo
                for p in patrones.values()
            ), f"falta el handler {prefijo}"

        # Ningun handler de boton se queda sin patron: sin el, el de cancelar
        # capturaba tambien los botones de servicio y profesional.
        sin_patron = [
            p for p in patrones.values() if p.pattern is None
        ]
        assert not sin_patron, "un handler de boton no debe ir sin patron"
