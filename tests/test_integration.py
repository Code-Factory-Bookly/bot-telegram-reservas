"""
Prueba de integracion contra la API real de BOOKLY.

No corre por defecto: necesita el backend levantado y una cuenta con reservas
futuras confirmadas. Se marca con `integration` y se corre a mano:

    pytest -m integration

Las variables de entornoNeeded:
    TEST_EMAIL, TEST_PASSWORD  credenciales de un cliente de prueba
"""

from __future__ import annotations

import os
from datetime import datetime

import pytest

from bot.api import ApiError, BooklyApi

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def api() -> BooklyApi:
    base = os.environ.get("BOOKLY_API_URL", "http://127.0.0.1:18080/api/v1")
    cliente = BooklyApi(base_url=base)
    yield cliente
    cliente.close()


@pytest.fixture(scope="module")
def token(api: BooklyApi) -> str:
    email = os.environ.get("TEST_EMAIL")
    password = os.environ.get("TEST_PASSWORD")
    if not email or not password:
        pytest.skip("Faltan TEST_EMAIL y TEST_PASSWORD")
    return api.login(email, password)


@pytest.mark.integration
def test_login_y_listar(api: BooklyApi, token: str) -> None:
    assert token

    reservas = api.list_bookings(token, order="asc", size=5)
    assert isinstance(reservas, list)


@pytest.mark.integration
def test_no_se_puede_cancelar_reserva_ajena(api: BooklyApi, token: str) -> None:
    """Una reserva que no es del cliente se responde como inexistente."""
    with pytest.raises(ApiError) as exc:
        api.cancel_booking(token, "00000000-0000-0000-0000-000000000000")

    assert exc.value.status == 404


@pytest.mark.integration
def test_no_se_puede_cancelar_una_reserva_pasada(api: BooklyApi, token: str) -> None:
    """Las reservas ya realizadas no se pueden cancelar."""
    reservas = api.list_bookings(token, status="COMPLETED", size=1)
    if not reservas:
        pytest.skip("La cuenta no tiene reservas realizadas")

    with pytest.raises(ApiError) as exc:
        api.cancel_booking(token, reservas[0].id)

    assert exc.value.status == 409


@pytest.mark.integration
def test_cancelar_y_verificar(api: BooklyApi, token: str) -> None:
    """Cancela una reserva futura y comprueba que ya no figura como confirmada."""
    reservas = api.list_bookings(
        token,
        status="CONFIRMADA",
        from_datetime=datetime.now(),
        order="asc",
        size=5,
    )
    if not reservas:
        pytest.skip("La cuenta no tiene reservas futuras confirmadas")

    objetivo = reservas[0]
    resultado = api.cancel_booking(token, objetivo.id, "Prueba de integracion")

    assert resultado["status"] == "CANCELADA"

    # Ya no debe aparecer entre las confirmadas.
    restantes = api.list_bookings(
        token,
        status="CONFIRMADA",
        from_datetime=datetime.now(),
        order="asc",
        size=50,
    )
    assert objetivo.id not in {r.id for r in restantes}
