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

from .api import ApiError, AuthError, BooklyApi, Booking
from .sessions import SessionStore

log = logging.getLogger(__name__)

# El backend exige 120 minutos de antelacion. Se avisa antes para que el
# usuario no llegue tarde y encuentre la puerta cerrada.
MIN_ADVANCE_MINUTES = 120

ESPERANDO_CORREO, ESPERANDO_CONTRASENA, LISTO = range(3)

HELP_TEXT = (
    "<b>BOOKLY</b> — tus reservas por Telegram.\n\n"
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

    async def bookings(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra las proximas citas del cliente."""
        token = self.sessions.get(self._chat_id(update))
        if token is None:
            context.user_data["accion"] = "reservas"
            await self._reply(update, "Para ver tus citas necesito tu correo de BOOKLY.")
            return ESPERANDO_CORREO

        await self._show_upcoming(update, token)
        return ConversationHandler.END

    async def cancel(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra las citas cancelables con botones."""
        token = self.sessions.get(self._chat_id(update))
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
                    "El correo o la contrasena no coinciden. "
                    "Escribime la contrasena otra vez.",
                )
                return ESPERANDO_CONTRASENA
            await self._reply(update, f"No pude iniciar sesion: {exc.message}")
            return ConversationHandler.END

        self.sessions.set(self._chat_id(update), email, token)
        context.user_data.pop("email", None)

        accion = context.user_data.pop("accion", "reservas")
        if accion == "cancelar":
            await self._show_cancellable(update, token)
        else:
            await self._show_upcoming(update, token)
        return ConversationHandler.END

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
        token = self.sessions.get(chat.id)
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
    application.add_handler(CallbackQueryHandler(bot.cancel_button))

    return application, bot
