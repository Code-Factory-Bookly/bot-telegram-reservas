"""
Bot de Telegram para consultar y cancelar reservas de BOOKLY.

El bot es un cliente de la API: no duplica reglas de negocio, solo traduce
la conversacion de Telegram a llamadas contra /api/v1.

Flujo:
    /start            -> mensaje de bienvenida
    /reservas         -> lista las proximas citas
    /cancelar         -> lista las citas cancelables con botones
    /salir            -> cierra la sesion del chat

Si el chat no tiene sesion, el bot pide correo y contrasena una vez y guarda
el token en memoria (hasta que caduca). Despues no vuelve a pedirlos.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from .api import ApiError, AuthError, BooklyApi, Booking, Service
from .sessions import SessionStore

log = logging.getLogger(__name__)

# El backend exige 120 minutos de antelacion. Se avisa antes para que el
# usuario no llegue tarde y encuentre la puerta cerrada.
MIN_ADVANCE_MINUTES = 120

# Estados de la conversacion de autenticacion. Al terminar la
# autenticacion se cierra el flujo (ConversationHandler.END): a partir de ahi
# el usuario ya tiene sesion y usa los comandos directamente.
ESPERANDO_CORREO, ESPERANDO_CONTRASENA = range(2)

# Cuantos servicios y horarios se muestran por mensaje. Telegram tolera
# bastante, pero una lista de 40 botones es ilegible en el movil.
MAX_SERVICIOS = 12
MAX_HORARIOS = 10
DIAS_BUSQUEDA = 7

HELP_TEXT = (
    "<b>BOOKLY</b> — tus reservas por Telegram.\n\n"
    "<b>/reservar</b> — agendar una cita\n"
    "<b>/servicios</b> — ver el catalogo completo\n"
    "<b>/reservas</b> — ver tus proximas citas\n"
    "<b>/cancelar</b> — cancelar una cita\n"
    "<b>/salir</b> — cerrar la sesion"
)


class BookingBot:
    """Maneja la conversacion del bot."""

    def __init__(self, api: BooklyApi, sessions: Optional[SessionStore] = None):
        self.api = api
        self.sessions = sessions or SessionStore()

    # ------------------------------------------------------------- utilidades

    async def _reply(
        self, update: Update, text: str, **kwargs: object
    ) -> None:
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(
            text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, **kwargs
        )

    def _chat_id(self, update: Update) -> int:
        chat = update.effective_chat
        return chat.id if chat else 0

    def _token(self, update: Update) -> Optional[str]:
        """Token JWT de la sesion del chat, o None si no hay sesion.

        Ojo: `sessions.get` devuelve el objeto Session; lo que necesita la API
        es su atributo `token`. Mandar el objeto entero hacia la API producia
        un encabezado "Bearer Session(...)" y el backend respondia 401.
        """
        session = self.sessions.get(self._chat_id(update))
        return session.token if session is not None else None

    def _email_of(self, update: Update) -> str:
        return self.context.user_data.get("email", "")  # type: ignore[union-attr]

    # -------------------------------------------------------------- comandos

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await self._reply(update, HELP_TEXT)
        return ConversationHandler.END

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await self._reply(update, HELP_TEXT)
        return ConversationHandler.END

    async def logout(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        self.sessions.clear(self._chat_id(update))
        context.user_data.pop("email", None)
        context.user_data.pop("accion", None)
        await self._reply(update, "Sesion cerrada. Hasta la proxima.")
        return ConversationHandler.END

    async def servicios(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra el catalogo completo de servicios."""
        try:
            catalogo = self.api.list_services()
        except ApiError as exc:
            await self._reply(update, f"No pude leer el catalogo: {exc.message}")
            return ConversationHandler.END

        if not catalogo:
            await self._reply(update, "No hay servicios disponibles todavia.")
            return ConversationHandler.END

        lineas = ["<b>Catalogo de servicios</b>", ""]
        for servicio in catalogo:
            minutos = (
                f" · {servicio.duration_minutes} min" if servicio.duration_minutes else ""
            )
            precio = f" · ${servicio.price:,.0f}" if servicio.price else ""
            lineas.append(f"• {servicio.name}{minutos}{precio}")

        await self._reply(update, "\n".join(lineas))
        return ConversationHandler.END

    async def bookings(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra las proximas citas del cliente."""
        token = self._token(update)
        if token is None:
            context.user_data["accion"] = "reservas"
            await self._reply(update, "Para ver tus citas necesito tu correo de BOOKLY.")
            return ESPERANDO_CORREO

        await self._show_upcoming(update, token)
        return ConversationHandler.END

    async def reservar(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra el catalogo para elegir servicio."""
        token = self._token(update)
        if token is None:
            context.user_data["accion"] = "reservar"
            await self._reply(update, "Para reservar necesito tu correo de BOOKLY.")
            return ESPERANDO_CORREO

        await self._show_services(update, token)
        return ConversationHandler.END

    async def cancel(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra las citas cancelables con botones."""
        token = self._token(update)
        if token is None:
            context.user_data["accion"] = "cancelar"
            await self._reply(update, "Para cancelar una cita necesito tu correo de BOOKLY.")
            return ESPERANDO_CORREO

        await self._show_cancellable(update, token)
        return ConversationHandler.END

    # ------------------------------------------------------------ autenticacion

    async def pedir_correo(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Captura el correo y pide la contrasena."""
        message = update.effective_message
        if message is None or message.text is None:
            return ESPERANDO_CORREO

        email = message.text.strip()
        if "@" not in email or "." not in email:
            await self._reply(update, "Ese correo no parece valido. Escribelo otra vez.")
            return ESPERANDO_CORREO

        context.user_data["email"] = email
        await self._reply(update, "Perfecto. Ahora escribime tu contrasena.")
        return ESPERANDO_CONTRASENA

    async def pedir_contrasena(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Autentica y sigue con la accion que pidio el usuario."""
        message = update.effective_message
        if message is None or message.text is None:
            return ESPERANDO_CONTRASENA

        email = context.user_data.get("email", "")
        password = message.text.strip()

        if not email:
            await self._reply(update, "Escribime primero tu correo.")
            return ESPERANDO_CORREO

        try:
            token = self.api.login(email, password)
        except AuthError as exc:
            if exc.is_credentials:
                await self._reply(
                    update,
                    "El correo o la contrasena no coinciden.\n"
                    "Revisa que la contrasena no tenga un punto o un espacio "
                    "de mas, y escribela otra vez.",
                )
                return ESPERANDO_CONTRASENA
            await self._reply(update, f"No pude iniciar sesion: {exc.message}")
            return ConversationHandler.END

        self.sessions.set(self._chat_id(update), email, token)
        context.user_data.pop("email", None)

        accion = context.user_data.pop("accion", "reservas")
        if accion == "cancelar":
            await self._show_cancellable(update, token)
        elif accion == "reservar":
            await self._show_services(update, token)
        else:
            await self._show_upcoming(update, token)
        return ConversationHandler.END

    # --------------------------------------------------------------- reservar

    async def _show_services(self, update: Update, token: str) -> None:
        """Primer paso: elegir servicio."""
        try:
            servicios = self.api.list_services()
        except ApiError as exc:
            await self._reply(update, f"No pude leer el catalogo: {exc.message}")
            return

        if not servicios:
            await self._reply(update, "No hay servicios disponibles todavia.")
            return

        botones = []
        lineas = ["<b>Elige el servicio</b>", ""]
        for servicio in servicios[:MAX_SERVICIOS]:
            minutos = f" · {servicio.duration_minutes} min" if servicio.duration_minutes else ""
            lineas.append(f"• {servicio.name}{minutos}")
            botones.append(
                InlineKeyboardButton(
                    servicio.name[:30],
                    callback_data=f"svc:{servicio.id}",
                )
            )

        teclado = InlineKeyboardMarkup([botones])
        await self._reply(update, "\n".join(lineas), reply_markup=teclado)

        if len(servicios) > MAX_SERVICIOS:
            await self._reply(
                update,
                f"Hay {len(servicios)} servicios; te muestro los primeros "
                f"{MAX_SERVICIOS}. Escribi /servicios para ver el catalogo completo.",
            )

    async def elegir_profesional(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Segundo paso: elegir con que profesional."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        service_id = (query.data or "").split(":", 1)[-1]
        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        try:
            profesionales = self.api.professionals_for_service(service_id)
        except ApiError as exc:
            await self._reply(update, f"No pude ver los profesionales: {exc.message}")
            return

        if not profesionales:
            await self._reply(update, "Ese servicio todavia no tiene profesionales.")
            return

        botones = [
            InlineKeyboardButton(
                profesional.full_name[:30],
                callback_data=f"prof:{service_id}:{profesional.id}",
            )
            for profesional in profesionales
        ]
        await self._reply(
            update,
            "<b>Con que profesional?</b>",
            reply_markup=InlineKeyboardMarkup([botones]),
        )

    async def elegir_horario(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Tercer paso: elegir dia y hora."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        _, service_id, professional_id = (query.data or "").split(":", 2)
        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        hoy = datetime.now().date()
        hasta = hoy + timedelta(days=DIAS_BUSQUEDA)
        try:
            dias = self.api.availability(
                token, professional_id, service_id, hoy, hasta
            )
        except ApiError as exc:
            await self._reply(update, f"No pude ver la disponibilidad: {exc.message}")
            return

        botones = []
        lineas = ["<b>Elige dia y hora</b>", ""]
        mostrados = 0
        for dia in dias:
            for slot in dia.slots:
                if mostrados >= MAX_HORARIOS:
                    break
                botones.append(
                    InlineKeyboardButton(
                        f"{dia.date[8:10]}/{dia.date[5:7]} {slot.start_time:%H:%M}",
                        callback_data=f"slot:{service_id}:{professional_id}:{slot.start_time:%Y-%m-%dT%H:%M:%S}",
                    )
                )
                lineas.append(f"• {dia.date} {slot.start_time:%H:%M}")
                mostrados += 1
            if mostrados >= MAX_HORARIOS:
                break

        if not botones:
            await self._reply(
                update,
                "Ese profesional no tiene horarios libres en los proximos dias.",
            )
            return

        await self._reply(
            update,
            "\n".join(lineas),
            reply_markup=InlineKeyboardMarkup([botones]),
        )

    async def confirmar_reserva(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Cuarto paso: confirmar y crear la reserva."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        _, service_id, professional_id, start_iso = (query.data or "").split(":", 3)
        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        inicio = datetime.fromisoformat(start_iso)
        try:
            servicios = {s.id: s for s in self.api.list_services()}
            profesionales = {
                p.id: p for p in self.api.professionals_for_service(service_id)
            }
        except ApiError as exc:
            await self._reply(update, f"No pude leer los datos: {exc.message}")
            return

        servicio = servicios.get(service_id)
        profesional = profesionales.get(professional_id)

        botones = [
            InlineKeyboardButton(
                "Confirmar", callback_data=f"ok:{service_id}:{professional_id}:{start_iso}"
            ),
            InlineKeyboardButton("Cancelar", callback_data="no"),
        ]
        texto = (
            "<b>Confirma la reserva</b>\n"
            f"Servicio: {servicio.name if servicio else '?'}\n"
            f"Profesional: {profesional.full_name if profesional else '?'}\n"
            f"Fecha: {inicio:%d/%m/%Y %H:%M}"
        )
        # Aviso: el backend exige 2 horas para poder cancelar despues. Si la
        # cita queda dentro de ese margen, el cliente tiene que saberlo antes
        # de confirmar y no despues.
        if inicio - datetime.now() < timedelta(minutes=MIN_ADVANCE_MINUTES):
            texto += (
                "\n\n<i>Ojo: esta cita queda a menos de 2 horas, asi que "
                "despues no se podra cancelar.</i>"
            )

        await self._reply(update, texto, reply_markup=InlineKeyboardMarkup([botones]))

    async def crear_reserva(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Quinto paso: la reserva confirmada."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        _, service_id, professional_id, start_iso = (query.data or "").split(":", 3)
        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        inicio = datetime.fromisoformat(start_iso)
        fin = inicio + timedelta(minutes=_duracion_del_servicio(self.api, service_id))

        try:
            resultado = self.api.create_booking(
                token, professional_id, service_id, inicio, fin
            )
        except ApiError as exc:
            await self._reply(update, f"No pude crear la reserva: {exc.message}")
            return

        await self._reply(
            update,
            "Reserva confirmada.\n"
            f"Fecha: {inicio:%d/%m/%Y %H:%M}\n"
            "Te llega un correo con el detalle.",
        )
        log.info("reserva creada: %s", resultado.get("id"))

    # ----------------------------------------------------------------- listado

    async def _show_upcoming(self, update: Update, token: str) -> None:
        ahora = datetime.now()
        try:
            reservas = self.api.list_bookings(
                token, from_datetime=ahora, order="asc", size=20
            )
        except ApiError as exc:
            await self._reply(update, f"No pude leer tus reservas: {exc.message}")
            return

        if not reservas:
            await self._reply(update, "No tenes reservas futuras.")
            return

        lineas = ["<b>Tus proximas citas</b>", ""]
        for reserva in reservas:
            lineas.append(_format_booking_line(reserva))
        await self._reply(update, "\n".join(lineas))

    async def _show_cancellable(self, update: Update, token: str) -> None:
        ahora = datetime.now()
        try:
            reservas = self.api.list_bookings(
                token, status="CONFIRMADA", from_datetime=ahora, order="asc", size=20
            )
        except ApiError as exc:
            await self._reply(update, f"No pude leer tus reservas: {exc.message}")
            return

        if not reservas:
            await self._reply(
                update, "No tenes citas confirmadas que puedas cancelar."
            )
            return

        botones: list[InlineKeyboardButton] = []
        lineas = ["<b>Citas que podes cancelar</b>", ""]
        bloqueadas = 0

        for reserva in reservas:
            linea = _format_booking_line(reserva)
            limite = reserva.start_time - timedelta(minutes=MIN_ADVANCE_MINUTES)
            if ahora > limite:
                linea += "  (falta menos de 2 horas: no se puede cancelar)"
                bloqueadas += 1
            else:
                botones.append(
                    InlineKeyboardButton(
                        f"Cancelar {reserva.start_time:%d/%m %H:%M}",
                        callback_data=f"cancelar:{reserva.id}",
                    )
                )
            lineas.append(linea)

        teclado = InlineKeyboardMarkup([botones]) if botones else None
        await self._reply(update, "\n".join(lineas), reply_markup=teclado)

        if bloqueadas and not botones:
            await self._reply(
                update,
                "Ninguna se puede cancelar todavia: el backend exige 2 horas "
                "de antelacion.",
            )

    # ------------------------------------------------------------- cancelacion

    async def cancel_button(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Callback de los botones de cancelar."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return

        await query.answer()

        booking_id = (query.data or "").split(":", 1)[-1]
        token = self._token(update)
        if token is None:
            await self._reply(
                update,
                "Tu sesion expiro. Escribi /cancelar para empezar de nuevo.",
            )
            return

        try:
            resultado = self.api.cancel_booking(token, booking_id)
        except ApiError as exc:
            await self._reply(update, f"No pude cancelar la cita: {exc.message}")
            return

        motivo = resultado.get("cancellationReason")
        extra = f"\nMotivo: {motivo}" if motivo else ""
        await self._reply(
            update,
            f"Cita cancelada.{extra}\nTe llega un correo con la confirmacion.",
        )


def _duracion_del_servicio(api: BooklyApi, service_id: str) -> int:
    """Duracion del servicio en minutos, para calcular el fin de la cita.

    Si el catalogo no se puede leer se asume una hora: el backend es el que
    valida que la cita dure lo que el servicio, asi que un valor aproximado
    solo afecta al texto que ve el usuario, no a la reserva.
    """
    try:
        for servicio in api.list_services():
            if servicio.id == service_id:
                return servicio.duration_minutes or 60
    except ApiError:
        pass
    return 60


def _format_booking_line(reserva: Booking) -> str:
    """Una linea legible por reserva.

    Los nombres vienen del backend y el mensaje se manda con parse_mode HTML:
    hay que escaparlos o un "&" suelta el formato y un "<" rompe el mensaje.
    """
    servicio = html.escape(reserva.service_name or "Servicio")
    profesional = html.escape(reserva.professional_name or "Profesional")
    estado = html.escape(
        {
            "CONFIRMADA": "confirmada",
            "CANCELADA": "cancelada",
            "COMPLETED": "realizada",
            "RESCHEDULED": "reprogramada",
        }.get(reserva.status, reserva.status.lower())
    )
    return (
        f"• <b>{reserva.start_time:%d/%m %H:%M}</b> — {servicio}\n"
        f"   con {profesional} · {estado}"
    )


def build_application(
    token: str, api: BooklyApi
) -> tuple[Application, BookingBot]:
    """Arma la aplicacion de python-telegram-bot con sus handlers."""
    application = Application.builder().token(token).build()
    bot = BookingBot(api)

    # Un ConversationHandler para el flujo con estados (autenticarse) y otro
    # para los comandos simples. Los comandos cancelan la conversacion en
    # curso para que /salir y /reservas siempre funcionen.
    autenticacion = ConversationHandler(
        entry_points=[
            CommandHandler("reservas", bot.bookings),
            CommandHandler("cancelar", bot.cancel),
            CommandHandler("reservar", bot.reservar),
        ],
        states={
            ESPERANDO_CORREO: [MessageHandler(filters.TEXT & ~filters.COMMAND, bot.pedir_correo)],
            ESPERANDO_CONTRASENA: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, bot.pedir_contrasena)
            ],
        },
        fallbacks=[
            CommandHandler("start", bot.start),
            CommandHandler("salir", bot.logout),
            MessageHandler(filters.TEXT & ~filters.COMMAND, bot.start),
        ],
        allow_reentry=True,
        conversation_timeout=600,
    )

    application.add_handler(autenticacion)
    application.add_handler(CommandHandler("start", bot.start))
    application.add_handler(CommandHandler("help", bot.help))
    application.add_handler(CommandHandler("salir", bot.logout))
    application.add_handler(CommandHandler("reservar", bot.reservar))
    application.add_handler(CommandHandler("servicios", bot.servicios))
    # Los handlers de botones van del mas especifico al mas general: cada
    # uno lleva su patron. Sin el patron, el de "cancelar" capturaba tambien
    # los botones de servicio y profesional y los tomaba por una reserva.
    application.add_handler(
        CallbackQueryHandler(
            bot.elegir_profesional,
            pattern=r"^svc:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            bot.elegir_horario,
            pattern=r"^prof:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            bot.confirmar_reserva,
            pattern=r"^slot:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            bot.crear_reserva,
            pattern=r"^ok:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            lambda update, context: update.callback_query.answer()
            if update.callback_query
            else None,
            pattern=r"^no$",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            bot.cancel_button,
            pattern=r"^cancelar:",
        )
    )

    return application, bot
