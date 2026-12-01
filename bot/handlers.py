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
# Con 20 entran todos los servicios del catalogo actual: si se superara,
# el bot avisaria y habria que paginar.
MAX_SERVICIOS = 20
MAX_HORARIOS = 10
DIAS_BUSQUEDA = 7

# Telegram acepta como maximo 64 bytes en el callback_data de un boton. Los ids
# del backend son UUID de 36 caracteres, asi que meterlos en el callback_data
# ("prof:<servicio>:<profesional>" = 78 bytes) hace que Telegram rechace el
# boton con BUTTON_DATA_INVALID y el flujo se quede colgado sin avisar.
#
# Solucion: en el callback_data va solo un indice ("svc:3", "prof:1", "slot:2")
# y el dato real (los UUID) se guarda en el estado del chat
# (context.user_data), que el bot conserva entre mensajes.
MAX_CALLBACK_BYTES = 64

# Claves del estado del flujo de reserva (por chat).
CLAVE_SERVICIOS = "reserva:servicios"          # lista de ids de servicios
CLAVE_SERVICIO = "reserva:servicio"            # id del servicio elegido
CLAVE_PROFESIONALES = "reserva:profesionales"  # lista de ids de profesionales
CLAVE_PROFESIONAL = "reserva:profesional"      # id del profesional elegido
CLAVE_SLOTS = "reserva:slots"                  # lista de horarios (ISO)
CLAVE_SLOT = "reserva:slot"                    # horario elegido (ISO)
CLAVE_DIAS = "reserva:dias"                    # fechas disponibles (ISO)
CLAVE_SLOTS_DIA = "reserva:slots-dia"           # horarios del dia elegido (ISO)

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

    async def horarios(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra los horarios de una fecha concreta.

        `/horarios` lista los dias con horas libres del servicio y profesional
        que ya se eligieron. `/horarios 2026-12-08` (o `08/12`) va directo a
        ese dia.
        """
        message = update.effective_message
        texto = (message.text or "") if message else ""
        partes = texto.split(maxsplit=1)
        fecha_pedida = partes[1].strip() if len(partes) > 1 else ""

        service_id = context.user_data.get(CLAVE_SERVICIO)
        professional_id = context.user_data.get(CLAVE_PROFESIONAL)
        if not service_id or not professional_id:
            await self._reply(
                update,
                "Primero elegi servicio y profesional con /reservar, "
                "despues usame /horarios.",
            )
            return ConversationHandler.END

        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return ConversationHandler.END

        if fecha_pedida:
            fecha = _normalizar_fecha(fecha_pedida)
            if fecha is None:
                await self._reply(
                    update,
                    "No entiendo la fecha. Usame el formato 2026-12-08 o 08/12.",
                )
                return ConversationHandler.END
            await self._mostrar_horarios_de(update, context, token, fecha)
            return ConversationHandler.END

        dias = self._dias_disponibles(token, professional_id, service_id)
        if dias is None:
            await self._reply(update, "No pude ver la disponibilidad.")
            return ConversationHandler.END

        con_horarios = [d for d in dias if d.slots]
        if not con_horarios:
            await self._reply(
                update, "Ese profesional no tiene horarios libres en los proximos dias."
            )
            return ConversationHandler.END

        await self._mostrar_dias(update, context, con_horarios)
        return ConversationHandler.END

    async def _mostrar_horarios_de(
        self, update, context, token: str, fecha: str
    ) -> None:
        """Muestra los horarios libres de una fecha, sin agendar."""
        service_id = context.user_data.get(CLAVE_SERVICIO)
        professional_id = context.user_data.get(CLAVE_PROFESIONAL)
        try:
            dias = self.api.availability(
                token, professional_id, service_id, fecha, fecha
            )
        except ApiError as exc:
            await self._reply(update, f"No pude ver los horarios: {exc.message}")
            return

        slots = [s for d in dias for s in d.slots]
        if not slots:
            await self._reply(
                update, f"El {_etiqueta_dia_larga(fecha)} no tiene horas libres."
            )
            return

        lineas = [f"<b>Horas libres del {_etiqueta_dia_larga(fecha)}</b>", ""]
        for s in slots:
            lineas.append(f"• {s.start_time:%H:%M}")

        await self._reply(update, "\n".join(lineas))

    async def servicios(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> int:
        """Muestra el catalogo completo de servicios, con botones para reservar.

        Antes esto era solo un listado de texto: los servicios que no cabian en
        los 12 botones de /reservar quedaban sin forma de reservarse. Ahora el
        catalogo completo tambien trae botones, asi que cualquier servicio del
        catalogo se puede agendar.
        """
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

        context.user_data[CLAVE_SERVICIOS] = [s.id for s in catalogo]
        context.user_data.pop(CLAVE_SERVICIO, None)
        context.user_data.pop(CLAVE_PROFESIONALES, None)
        context.user_data.pop(CLAVE_PROFESIONAL, None)
        context.user_data.pop(CLAVE_SLOTS, None)
        context.user_data.pop(CLAVE_SLOT, None)

        botones = [
            InlineKeyboardButton(servicio.name[:30], callback_data=f"svc:{indice}")
            for indice, servicio in enumerate(catalogo)
        ]
        teclado = InlineKeyboardMarkup(_en_filas(botones, 2)) if botones else None

        await self._reply(
            update,
            "\n".join(lineas) + "\n\n<i>Elegí un servicio para reservar:</i>",
            reply_markup=teclado,
        )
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

        await self._show_services(update, token, context)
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
            await self._show_services(update, token, context)
        else:
            await self._show_upcoming(update, token)
        return ConversationHandler.END

    # --------------------------------------------------------------- reservar

    async def _show_services(
        self, update: Update, token: str, context: ContextTypes.DEFAULT_TYPE,
        limite: int = MAX_SERVICIOS,
    ) -> None:
        """Primer paso: elegir servicio.

        Los botones llevan el indice del servicio, no su id: el id va en el
        estado del chat. Asi el callback_data siempre cabe en los 64 bytes que
        acepta Telegram.
        """
        try:
            servicios = self.api.list_services()
        except ApiError as exc:
            await self._reply(update, f"No pude leer el catalogo: {exc.message}")
            return

        if not servicios:
            await self._reply(update, "No hay servicios disponibles todavia.")
            return

        context.user_data[CLAVE_SERVICIOS] = [s.id for s in servicios]
        context.user_data.pop(CLAVE_SERVICIO, None)
        context.user_data.pop(CLAVE_PROFESIONALES, None)
        context.user_data.pop(CLAVE_PROFESIONAL, None)
        context.user_data.pop(CLAVE_SLOTS, None)
        context.user_data.pop(CLAVE_SLOT, None)

        botones = []
        lineas = ["<b>Elige el servicio</b>", ""]
        for indice, servicio in enumerate(servicios[:limite]):
            minutos = f" · {servicio.duration_minutes} min" if servicio.duration_minutes else ""
            lineas.append(f"• {servicio.name}{minutos}")
            botones.append(
                InlineKeyboardButton(
                    servicio.name[:30],
                    callback_data=f"svc:{indice}",
                )
            )

        teclado = InlineKeyboardMarkup(_en_filas(botones, 2))
        await self._reply(update, "\n".join(lineas), reply_markup=teclado)

        if len(servicios) > limite:
            await self._reply(
                update,
                f"Hay {len(servicios)} servicios; te muestro los primeros "
                f"{limite}. Escribi /servicios para ver el catalogo completo.",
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

        indice = _indice(query.data, "svc:")
        ids = context.user_data.get(CLAVE_SERVICIOS) or []
        if indice is None or not (0 <= indice < len(ids)):
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return

        service_id = ids[indice]
        context.user_data[CLAVE_SERVICIO] = service_id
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

        context.user_data[CLAVE_PROFESIONALES] = [p.id for p in profesionales]
        botones = [
            InlineKeyboardButton(
                profesional.full_name[:30],
                callback_data=f"prof:{indice}",
            )
            for indice, profesional in enumerate(profesionales)
        ]
        await self._reply(
            update,
            "<b>Con que profesional?</b>",
            reply_markup=InlineKeyboardMarkup(_en_filas(botones, 2)),
        )

    async def elegir_horario(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Tercer paso: elegir el dia."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        indice = _indice(query.data, "prof:")
        profesionales = context.user_data.get(CLAVE_PROFESIONALES) or []
        service_id = context.user_data.get(CLAVE_SERVICIO)
        if indice is None or not (0 <= indice < len(profesionales)) or not service_id:
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return

        professional_id = profesionales[indice]
        context.user_data[CLAVE_PROFESIONAL] = professional_id
        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        dias = self._dias_disponibles(token, professional_id, service_id)
        if dias is None:
            return

        # Solo los dias que tienen alguna hora libre.
        con_horarios = [d for d in dias if d.slots]
        if not con_horarios:
            await self._reply(
                update,
                "Ese profesional no tiene horarios libres en los proximos dias.",
            )
            return

        await self._mostrar_dias(update, context, con_horarios)

    async def _mostrar_dias(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, dias: list
    ) -> None:
        """Muestra los dias con horas libres, con un boton por dia."""
        fechas = [d.date for d in dias]
        context.user_data[CLAVE_DIAS] = fechas

        botones = [
            InlineKeyboardButton(
                f"{_etiqueta_dia(d.date)} · {len(d.slots)} horarios",
                callback_data=f"dia:{i}",
            )
            for i, d in enumerate(dias)
        ]
        lineas = [
            "<b>Elige el dia</b>",
            "",
            f"Estos son los proximos {DIAS_BUSQUEDA} dias con horas libres.",
        ]

        await self._reply(
            update,
            "\n".join(lineas),
            reply_markup=InlineKeyboardMarkup(_en_filas(botones, 2)),
        )

    async def ver_horarios_del_dia(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Cuarto paso: elegir la hora dentro del dia elegido."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        # "← Otro dia" vuelve a la lista de dias.
        if (query.data or "") == "dia:volver":
            await self._mostrar_dias(update, context)
            return

        indice = _indice(query.data, "dia:")
        fechas = context.user_data.get(CLAVE_DIAS) or []
        service_id = context.user_data.get(CLAVE_SERVICIO)
        professional_id = context.user_data.get(CLAVE_PROFESIONAL)
        if indice is None or not (0 <= indice < len(fechas)) or not service_id or not professional_id:
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return

        token = self._token(update)
        if token is None:
            await self._reply(update, "Tu sesion expiro. Escribi /reservar otra vez.")
            return

        fecha = fechas[indice]
        try:
            dias = self.api.availability(
                token, professional_id, service_id, fecha, fecha
            )
        except ApiError as exc:
            await self._reply(update, f"No pude ver los horarios: {exc.message}")
            return

        slots = [s for d in dias for s in d.slots]
        if not slots:
            await self._reply(
                update, f"El {fecha} ya no tiene horarios libres. Escribe /reservar otra vez."
            )
            return

        isos = [s.start_time.strftime("%Y-%m-%dT%H:%M:%S") for s in slots]
        context.user_data[CLAVE_SLOTS_DIA] = isos
        context.user_data[CLAVE_SLOTS] = isos

        botones = [
            InlineKeyboardButton(
                f"{s.start_time:%H:%M}",
                callback_data=f"slot:{i}",
            )
            for i, s in enumerate(slots)
        ]
        botones.append(
            InlineKeyboardButton("← Otro dia", callback_data="dia:volver")
        )

        lineas = [f"<b>Horas libres del {_etiqueta_dia_larga(fecha)}</b>", ""]
        for s in slots:
            lineas.append(f"• {s.start_time:%H:%M}")

        await self._reply(
            update,
            "\n".join(lineas),
            reply_markup=InlineKeyboardMarkup(_en_filas(botones, 3)),
        )

    def _dias_disponibles(self, token, professional_id, service_id):
        """Dias con disponibilidad en la ventana de busqueda, o None si falla."""
        hoy = datetime.now().date()
        hasta = hoy + timedelta(days=DIAS_BUSQUEDA)
        try:
            return self.api.availability(token, professional_id, service_id, hoy, hasta)
        except ApiError as exc:
            return None

    async def confirmar_reserva(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Cuarto paso: confirmar y crear la reserva."""
        query = update.callback_query
        chat = update.effective_chat
        if query is None or chat is None:
            return
        await query.answer()

        indice = _indice(query.data, "slot:")
        slots = context.user_data.get(CLAVE_SLOTS) or []
        service_id = context.user_data.get(CLAVE_SERVICIO)
        professional_id = context.user_data.get(CLAVE_PROFESIONAL)
        if indice is None or not (0 <= indice < len(slots)):
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return
        if not service_id or not professional_id:
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return

        start_iso = slots[indice]
        context.user_data[CLAVE_SLOT] = start_iso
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
            InlineKeyboardButton("Confirmar", callback_data="ok"),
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

        if (query.data or "") != "ok":
            return

        start_iso = context.user_data.get(CLAVE_SLOT)
        service_id = context.user_data.get(CLAVE_SERVICIO)
        professional_id = context.user_data.get(CLAVE_PROFESIONAL)
        if not start_iso or not service_id or not professional_id:
            await self._reply(
                update,
                "La conversacion se reinicio. Escribi /reservar para empezar de nuevo.",
            )
            return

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

    async def cancelar_reserva(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """El usuario no quiere confirmar: se descarta el flujo."""
        query = update.callback_query
        if query is None:
            return
        await query.answer()
        for clave in (CLAVE_SERVICIOS, CLAVE_SERVICIO, CLAVE_PROFESIONALES,
                      CLAVE_PROFESIONAL, CLAVE_SLOTS, CLAVE_SLOT):
            context.user_data.pop(clave, None)
        await self._reply(update, "Listo, no reserve nada. Escribi /reservar cuando quieras.")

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


def _etiqueta_dia(fecha_iso: str) -> str:
    """Fecha corta para un boton: "08/12"."""
    return f"{fecha_iso[8:10]}/{fecha_iso[5:7]}"


def _etiqueta_dia_larga(fecha_iso: str) -> str:
    """Fecha con dia de la semana: "lunes 08/12"."""
    try:
        dia = datetime.fromisoformat(fecha_iso).strftime("%A")
    except ValueError:
        dia = ""
    meses = {
        "Monday": "lunes", "Tuesday": "martes", "Wednesday": "miercoles",
        "Thursday": "jueves", "Friday": "viernes", "Saturday": "sabado",
        "Sunday": "domingo",
    }
    nombre = meses.get(dia, "")
    return f"{nombre} {_etiqueta_dia(fecha_iso)}" if nombre else _etiqueta_dia(fecha_iso)


def _nombre_profesional(dias) -> str:
    """Nombre del profesional, si se pudo deducir."""
    return "ese profesional"


def _normalizar_fecha(texto: str) -> Optional[str]:
    """Acepta "2026-12-08" o "08/12" y devuelve "2026-12-08"."""
    texto = texto.strip()
    try:
        if "/" in texto:
            dia, mes = texto.split("/")[:2]
            anio = datetime.now().year
            return datetime(int(anio), int(mes), int(dia)).strftime("%Y-%m-%d")
        return datetime.fromisoformat(texto).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def _indice(data: Optional[str], prefijo: str) -> Optional[int]:
    """Indice que viene en el callback_data, o None si no tiene ese formato.

    Devolver None en vez de reventar con ValueError importa: un boton viejo o
    un callback corrupto no puede dejar al usuario sin respuesta.
    """
    if not data or not data.startswith(prefijo):
        return None
    try:
        return int(data[len(prefijo):])
    except ValueError:
        return None


def _en_filas(botones: list[InlineKeyboardButton], por_fila: int = 2) -> list[list[InlineKeyboardButton]]:
    """Parte los botones en filas: en el movil una fila de 12 es ilegible."""
    return [botones[i:i + por_fila] for i in range(0, len(botones), por_fila)]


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
    application.add_handler(CommandHandler("horarios", bot.horarios))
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
            bot.ver_horarios_del_dia,
            pattern=r"^dia:",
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
            bot.cancelar_reserva,
            pattern=r"^no$",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            bot.cancel_button,
            pattern=r"^cancelar:",
        )
    )

    # Si un handler revienta (un boton viejo, un estado perdido, la API caida),
    # el usuario se queda sin respuesta y parece que el bot se colgó. Con este
    # manejador siempre se le avisa que algo fallo y como reintentar.
    async def _error_de_actualizacion(
        update: object, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        log.error("error manejando una actualizacion", exc_info=context.error)
        query = getattr(update, "callback_query", None)
        if query is not None:
            try:
                await query.answer()
            except Exception:  # noqa: BLE001 - no podemos fallar otra vez
                pass
        message = getattr(update, "effective_message", None)
        if message is not None:
            try:
                await message.reply_text(
                    "Uy, algo fallo de mi lado. Escribi /reservar para empezar de nuevo."
                )
            except Exception:  # noqa: BLE001
                pass

    application.add_error_handler(_error_de_actualizacion)

    return application, bot
