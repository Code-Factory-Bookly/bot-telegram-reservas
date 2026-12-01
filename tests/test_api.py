"""
Tests del cliente de la API de Bookly.

No usan la red: el transporte HTTP se simula con httpx.MockTransport, asi que
el contrato (URL, parametros, cuerpo y manejo de errores) queda verificado
sin depender del backend.
"""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from bot.api import ApiError, AuthError, BooklyApi

BASE = "http://api.test/api/v1"

RESERVA = {
    "id": "11111111-1111-4111-8111-111111111111",
    "customerId": "22222222-2222-4222-8222-222222222222",
    "professionalId": "33333333-3333-4333-8333-333333333333",
    "serviceId": "44444444-4444-4444-8444-444444444444",
    "serviceName": "Corte clásico",
    "professionalName": "Cristian Lopez",
    "startTime": "2026-12-02T08:00:00",
    "endTime": "2026-12-02T08:45:00",
    "status": "CONFIRMADA",
    "priceAtBooking": 85000.0,
    "cancellationReason": None,
}


def api_con(handler) -> BooklyApi:
    transport = httpx.MockTransport(handler)
    return BooklyApi(base_url=BASE, client=httpx.Client(transport=transport))


class TestLogin:
    def test_devuelve_el_token(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v1/auth/login"
            body = json.loads(request.content)
            assert body == {"email": "cliente@bookly.local", "password": "secreto"}
            return httpx.Response(200, json={"accessToken": "jwt-123"})

        assert api_con(handler).login("cliente@bookly.local", "secreto") == "jwt-123"

    def test_credenciales_invalidas_dan_auth_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401,
                json={
                    "errorCode": "INVALID_CREDENTIALS",
                    "message": "El correo o la contraseña son incorrectos",
                },
            )

        with pytest.raises(AuthError) as exc:
            api_con(handler).login("cliente@bookly.local", "mala")

        assert exc.value.is_credentials
        assert "incorrectos" in exc.value.message

    def test_cuenta_con_mfa_no_devuelve_token(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "accessToken": None,
                    "mfaRequired": True,
                    "mfaToken": "mfa-abc",
                },
            )

        with pytest.raises(AuthError) as exc:
            api_con(handler).login("admin@bookly.local", "secreto")

        assert exc.value.error_code == "MFA_REQUIRED"

    def test_servidor_caido_da_error_legible(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no hay nadie en el otro lado")

        with pytest.raises(AuthError) as exc:
            api_con(handler).login("cliente@bookly.local", "secreto")

        assert "No se pudo contactar" in exc.value.message


class TestListBookings:
    def test_pide_el_historial_con_el_token(self) -> None:
        capturado: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            capturado["path"] = request.url.path
            capturado["auth"] = request.headers.get("Authorization")
            capturado["params"] = dict(request.url.params)
            return httpx.Response(
                200,
                json={"content": [RESERVA], "page": 0, "size": 20, "totalElements": 1},
            )

        reservas = api_con(handler).list_bookings(
            "jwt-123", status="CONFIRMADA", order="asc", size=20
        )

        assert capturado["path"] == "/api/v1/reservas/cliente/historial"
        assert capturado["auth"] == "Bearer jwt-123"
        assert capturado["params"] == {
            "page": "0",
            "size": "20",
            "order": "asc",
            "status": "CONFIRMADA",
        }
        assert len(reservas) == 1

    def test_mapea_la_reserva(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"content": [RESERVA], "page": 0, "size": 20, "totalElements": 1},
            )

        reserva = api_con(handler).list_bookings("jwt-123")[0]

        assert reserva.id == RESERVA["id"]
        assert reserva.service_name == "Corte clásico"
        assert reserva.professional_name == "Cristian Lopez"
        assert reserva.status == "CONFIRMADA"
        assert reserva.start_time == datetime(2026, 12, 2, 8, 0)
        assert reserva.end_time == datetime(2026, 12, 2, 8, 45)
        assert reserva.price == 85000.0
        assert reserva.is_cancellable

    def test_solo_confirmadas_son_cancelables(self) -> None:
        cancelada = {**RESERVA, "status": "CANCELADA"}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"content": [cancelada], "page": 0, "size": 20, "totalElements": 1},
            )

        assert api_con(handler).list_bookings("jwt-123")[0].is_cancellable is False

    def test_rango_de_fechas_en_formato_iso_sin_zona(self) -> None:
        capturado: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            capturado["params"] = dict(request.url.params)
            return httpx.Response(
                200, json={"content": [], "page": 0, "size": 20, "totalElements": 0}
            )

        api_con(handler).list_bookings(
            "jwt-123",
            from_datetime=datetime(2026, 12, 1, 0, 0),
            to_datetime=datetime(2026, 12, 31, 23, 59, 59),
        )

        assert capturado["params"]["from"] == "2026-12-01T00:00:00"
        assert capturado["params"]["to"] == "2026-12-31T23:59:59"

    def test_error_del_servidor_propaga_el_mensaje(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"errorCode": "UNAUTHORIZED", "message": "Se requiere autenticación"})

        with pytest.raises(ApiError) as exc:
            api_con(handler).list_bookings("jwt-vencido")

        assert exc.value.status == 401
        assert "autenticación" in exc.value.message


class TestCancelBooking:
    def test_hace_patch_con_el_id(self) -> None:
        capturado: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            capturado["method"] = request.method
            capturado["path"] = request.url.path
            capturado["body"] = json.loads(request.content)
            capturado["auth"] = request.headers.get("Authorization")
            return httpx.Response(
                200,
                json={
                    "bookingId": RESERVA["id"],
                    "status": "CANCELADA",
                    "cancelledAt": "2026-12-01T10:00:00",
                    "cancellationReason": "Cambio de planes",
                },
            )

        resultado = api_con(handler).cancel_booking("jwt-123", RESERVA["id"], "Cambio de planes")

        assert capturado["method"] == "PATCH"
        assert capturado["path"] == f"/api/v1/reservas/{RESERVA['id']}/cancelacion"
        assert capturado["body"] == {"reason": "Cambio de planes"}
        assert capturado["auth"] == "Bearer jwt-123"
        assert resultado["status"] == "CANCELADA"

    def test_sin_motivo_manda_cuerpo_vacio(self) -> None:
        capturado: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            capturado["body"] = json.loads(request.content)
            return httpx.Response(200, json={"status": "CANCELADA"})

        api_con(handler).cancel_booking("jwt-123", RESERVA["id"])
        assert capturado["body"] == {}

    def test_reserva_ajena_da_404(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                404, json={"errorCode": "NOT_FOUND", "message": "Reserva no encontrada"}
            )

        with pytest.raises(ApiError) as exc:
            api_con(handler).cancel_booking("jwt-123", "otra-reserva")

        assert exc.value.status == 404

    def test_ya_cancelada_da_409(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                409,
                json={
                    "errorCode": "CONFLICT",
                    "message": "Solo se pueden cancelar reservas confirmadas",
                },
            )

        with pytest.raises(ApiError) as exc:
            api_con(handler).cancel_booking("jwt-123", RESERVA["id"])

        assert exc.value.status == 409
        assert "confirmadas" in exc.value.message

    def test_falta_antelacion_da_409(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                409,
                json={
                    "errorCode": "CONFLICT",
                    "message": "La reserva debe cancelarse con al menos 120 minutos de anticipacion",
                },
            )

        with pytest.raises(ApiError) as exc:
            api_con(handler).cancel_booking("jwt-123", RESERVA["id"])

        assert "120 minutos" in exc.value.message

    def test_motivo_se_recorta_a_500(self) -> None:
        capturado: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            capturado["body"] = json.loads(request.content)
            return httpx.Response(200, json={"status": "CANCELADA"})

        api_con(handler).cancel_booking("jwt-123", RESERVA["id"], "x" * 900)
        assert len(capturado["body"]["reason"]) == 500  # type: ignore[index]


class TestAvailabilityConFechas:
    """La disponibilidad se consulta con la ventana y con un dia concreto.

    El cliente acepta `date` (ventana de busqueda) y texto ISO (un dia), y
    en los dos casos el backend espera el formato yyyy-MM-dd.
    """

    def _api(self, capturado):
        def handler(request: httpx.Request) -> httpx.Response:
            capturado.update(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "professionalId": "p",
                    "serviceId": "s",
                    "durationMinutes": 45,
                    "from": "2026-12-03",
                    "to": "2026-12-03",
                    "available": True,
                    "message": None,
                    "days": [],
                },
            )

        return api_con(handler)

    def test_acepta_un_objeto_date(self) -> None:
        from datetime import date

        capturado: dict[str, object] = {}
        self._api(capturado).availability(
            "jwt", "prof", "svc", date(2026, 12, 3), date(2026, 12, 9)
        )

        assert capturado["desde"] == "2026-12-03"
        assert capturado["hasta"] == "2026-12-09"

    def test_acepta_texto_iso(self) -> None:
        capturado: dict[str, object] = {}
        self._api(capturado).availability(
            "jwt", "prof", "svc", "2026-12-03", "2026-12-03"
        )

        assert capturado["desde"] == "2026-12-03"
        assert capturado["hasta"] == "2026-12-03"
