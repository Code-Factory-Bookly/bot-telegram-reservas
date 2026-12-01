"""
Tests del formato de las respuestas y de las sesiones en memoria.
"""

from __future__ import annotations

import time
from datetime import datetime

from bot.api import Booking
from bot.handlers import MIN_ADVANCE_MINUTES, _format_booking_line
from bot.sessions import Session, SessionStore


def make_booking(**kwargs) -> Booking:
    base = {
        "id": "11111111-1111-4111-8111-111111111111",
        "start_time": datetime(2026, 12, 2, 8, 0),
        "end_time": datetime(2026, 12, 2, 8, 45),
        "status": "CONFIRMADA",
        "service_name": "Corte clásico",
        "professional_name": "Cristian Lopez",
        "cancellation_reason": None,
        "price": 85000.0,
    }
    base.update(kwargs)
    return Booking(**base)  # type: ignore[arg-type]


class TestFormato:
    def test_muestra_fecha_servicio_y_profesional(self) -> None:
        linea = _format_booking_line(make_booking())

        assert "02/12 08:00" in linea
        assert "Corte clásico" in linea
        assert "Cristian Lopez" in linea
        assert "confirmada" in linea

    def test_traduce_el_estado(self) -> None:
        assert "cancelada" in _format_booking_line(make_booking(status="CANCELADA"))
        assert "realizada" in _format_booking_line(make_booking(status="COMPLETED"))
        assert "reprogramada" in _format_booking_line(make_booking(status="RESCHEDULED"))

    def test_sin_nombres_usa_texto_generico(self) -> None:
        linea = _format_booking_line(
            make_booking(service_name=None, professional_name=None)
        )

        assert "Servicio" in linea
        assert "Profesional" in linea

    def test_escapa_el_html_que_viene_del_backend(self) -> None:
        linea = _format_booking_line(
            make_booking(service_name="Corte & <color>", professional_name="A & B")
        )

        # El "&" y el "<" del nombre del servicio no pueden romper el formato.
        assert "&amp;" in linea
        assert "&lt;color&gt;" in linea
        # Los <b> que pone el bot siguen siendo los unicos tags.
        assert linea.count("<b>") == linea.count("</b>") == 1
        assert "<color>" not in linea

    def test_escapa_un_nombre_con_comilla(self) -> None:
        linea = _format_booking_line(make_booking(service_name='Corte "especial"'))

        # Las comillas dobles se escapan: no pueden romper el HTML de Telegram.
        assert "&quot;especial&quot;" in linea
        assert '"especial"' not in linea


class TestSesiones:
    def test_guarda_y_recupera(self) -> None:
        store = SessionStore()
        store.set(42, "cliente@bookly.local", "jwt-1")

        sesion = store.get(42)
        assert sesion is not None
        assert sesion.email == "cliente@bookly.local"
        assert sesion.token == "jwt-1"

    def test_chat_desconocido_no_tiene_sesion(self) -> None:
        assert SessionStore().get(999) is None

    def test_cerrar_sesion(self) -> None:
        store = SessionStore()
        store.set(42, "cliente@bookly.local", "jwt-1")
        store.clear(42)

        assert store.get(42) is None

    def test_sesion_expirada_se_descarta(self) -> None:
        store = SessionStore()
        # Una sesion creada hace dos horas ya esta vencida.
        store.set(42, "cliente@bookly.local", "jwt-1")
        sesion = store.get(42)
        assert sesion is not None

        vencida = Session(email="cliente@bookly.local", token="jwt-1")
        vencida.created_at = time.time() - 7200
        store._sessions[42] = vencida

        assert store.get(42) is None
        assert 42 not in store._sessions

    def test_el_margen_de_renovacion_es_prudente(self) -> None:
        sesion = Session(email="a@b.local", token="t")
        # Justo antes del límite sigue viva.
        sesion.created_at = time.time() - (3600 - 130)
        assert sesion.is_expired is False
        # Pasado el límite, vencida.
        sesion.created_at = time.time() - (3600 - 110)
        assert sesion.is_expired is True


class TestMargenDeAntelacion:
    def test_el_margen_es_el_que_pide_el_backend(self) -> None:
        # El backend rechaza con 409 cuando faltan menos de 120 minutos.
        assert MIN_ADVANCE_MINUTES == 120
