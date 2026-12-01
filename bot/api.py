"""
Cliente de la API de Bookly.

El bot no modifica la API: la consume. Estos tres endpoints son suficientes
para el flujo completo de cancelar reservas:

    POST   /api/v1/auth/login                       -> token del cliente
    GET    /api/v1/reservas/cliente/historial       -> reservas propias
    PATCH  /api/v1/reservas/{id}/cancelacion        -> cancela una reserva

La API es la unica fuente de verdad: el bot no decide a quien pertenece una
reserva ni si se puede cancelar. Eso lo resuelve el backend, y sus errores
(404 "Reserva no encontrada" para reservas ajenas, 409 "Solo se pueden
cancelar reservas confirmadas", 409 "debe cancelarse con al menos 120
minutos de anticipacion") se leen tal cual para explicarle al cliente.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

import httpx

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:18080/api/v1"
DEFAULT_TIMEOUT = 15.0


class ApiError(Exception):
    """Error devuelto por la API, con su codigo y su mensaje original."""

    def __init__(self, status: int, message: str, error_code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error_code = error_code

    @property
    def is_credentials(self) -> bool:
        return self.error_code == "INVALID_CREDENTIALS"

    @property
    def is_locked(self) -> bool:
        return self.status == 423 or self.error_code == "ACCOUNT_LOCKED"


class AuthError(ApiError):
    """Las credenciales no sirvieron."""


@dataclass(frozen=True)
class Service:
    """Un servicio del catalogo."""

    id: str
    name: str
    duration_minutes: int
    price: Optional[float] = None
    category: Optional[str] = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Service":
        return cls(
            id=data["id"],
            name=data["name"],
            duration_minutes=int(data.get("durationMinutes") or 0),
            price=_parse_price(data.get("price")),
            category=data.get("category"),
        )


@dataclass(frozen=True)
class Professional:
    """Un profesional que ofrece un servicio."""

    id: str
    full_name: str

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Professional":
        return cls(id=data["id"], full_name=data.get("fullName") or "Profesional")


@dataclass(frozen=True)
class Slot:
    """Una franja disponible."""

    start_time: datetime
    end_time: datetime

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Slot":
        return cls(
            start_time=_parse_datetime(data["startTime"]),
            end_time=_parse_datetime(data["endTime"]),
        )


@dataclass(frozen=True)
class DayAvailability:
    """Los horarios libres de un dia."""

    date: str
    slots: list[Slot]

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "DayAvailability":
        return cls(
            date=data["date"],
            slots=[Slot.from_api(s) for s in data.get("slots", [])],
        )


@dataclass(frozen=True)
class Booking:

    """Una reserva tal como la devuelve el backend."""

    id: str
    start_time: datetime
    end_time: datetime
    status: str
    service_name: Optional[str]
    professional_name: Optional[str]
    cancellation_reason: Optional[str] = None
    price: Optional[float] = None

    @property
    def is_cancellable(self) -> bool:
        return self.status == "CONFIRMADA"

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Booking":
        return cls(
            id=data["id"],
            start_time=_parse_datetime(data["startTime"]),
            end_time=_parse_datetime(data["endTime"]),
            status=data["status"],
            service_name=data.get("serviceName"),
            professional_name=data.get("professionalName"),
            cancellation_reason=data.get("cancellationReason"),
            price=_parse_price(data.get("priceAtBooking")),
        )


def _parse_datetime(value: str) -> datetime:
    """El backend manda LocalDateTime sin zona: "2026-12-02T08:00:00"."""
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.min


def _como_iso(valor: "date | str") -> str:
    """Fecha en formato ISO, venga como `date` o como texto."""
    if isinstance(valor, str):
        return valor
    return valor.isoformat()


def _parse_price(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class BooklyApi:
    """Cliente HTTP de la API de Bookly."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        client: Optional[httpx.Client] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "BooklyApi":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ auth

    def login(self, email: str, password: str) -> str:
        """Autentica a un cliente y devuelve su token JWT.

        Solo los administradores tienen MFA, asi que para un cliente el login
        es directo. Si la cuenta tiene MFA activado, el backend responde con
        un mfaToken en vez de un accessToken y aqui se avisa.
        """
        payload = {"email": email.strip(), "password": password}
        try:
            response = self._client.post(f"{self.base_url}/auth/login", json=payload)
        except httpx.HTTPError as exc:
            raise AuthError(0, f"No se pudo contactar al servidor: {exc}") from exc

        if response.status_code >= 400:
            error = _error_from(response)
            # Un fallo de login siempre es de autenticacion, aunque el backend
            # lo devuelva como un error generico de la API.
            raise AuthError(error.status, error.message, error.error_code)

        data = response.json()
        token = data.get("accessToken")
        if not token:
            if data.get("mfaRequired") or data.get("mfaSetupRequired"):
                raise AuthError(
                    response.status_code,
                    "Esta cuenta tiene verificacion en dos pasos. "
                    "Entra desde la app web para gestionarla.",
                    error_code="MFA_REQUIRED",
                )
            raise AuthError(response.status_code, "El servidor no devolvio un token.")

        log.info("sesion iniciada para %s", email)
        return token

    # -------------------------------------------------------------- reservas

    def list_bookings(
        self,
        token: str,
        *,
        status: Optional[str] = None,
        from_datetime: Optional[datetime] = None,
        to_datetime: Optional[datetime] = None,
        page: int = 0,
        size: int = 20,
        order: str = "asc",
    ) -> list[Booking]:
        """Lista las reservas del cliente autenticado."""
        params: dict[str, Any] = {"page": page, "size": size, "order": order}
        if status:
            params["status"] = status
        if from_datetime:
            params["from"] = from_datetime.strftime("%Y-%m-%dT%H:%M:%S")
        if to_datetime:
            params["to"] = to_datetime.strftime("%Y-%m-%dT%H:%M:%S")

        response = self._client.get(
            f"{self.base_url}/reservas/cliente/historial",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise _error_from(response)

        data = response.json()
        return [Booking.from_api(item) for item in data.get("content", [])]

    # ------------------------------------------------------- catalogo y agenda

    def list_services(self) -> list[Service]:
        """Servicios activos del catalogo. Es publico: no pide token."""
        response = self._client.get(f"{self.base_url}/servicios")
        if response.status_code >= 400:
            raise _error_from(response)

        return [
            Service.from_api(item)
            for item in response.json()
            if item.get("status", "ACTIVO") == "ACTIVO"
            # Se descartan los servicios de prueba que deja la suite E2E
            # ("E2E ..."): no son parte del catalogo real.
            and not item.get("name", "").startswith("E2E")
        ]

    def professionals_for_service(self, service_id: str) -> list[Professional]:
        """Profesionales que ofrecen un servicio."""
        response = self._client.get(f"{self.base_url}/servicios/{service_id}/profesionales")
        if response.status_code >= 400:
            raise _error_from(response)

        return [Professional.from_api(item) for item in response.json()]

    def availability(
        self,
        token: str,
        professional_id: str,
        service_id: str,
        from_date: "date | str",
        to_date: "date | str",
    ) -> list[DayAvailability]:
        """Franjas libres de un profesional para un servicio, por dia.

        El backend exige los cuatro parametros; si falta alguno responde 400.
        Las fechas admiten un `date` o un texto ISO: el bot consulta la
        ventana con fechas y un dia concreto con texto.
        """
        params = {
            "profesionalId": professional_id,
            "servicioId": service_id,
            "desde": _como_iso(from_date),
            "hasta": _como_iso(to_date),
        }
        response = self._client.get(
            f"{self.base_url}/disponibilidad",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise _error_from(response)

        data = response.json()
        return [DayAvailability.from_api(day) for day in data.get("days", [])]

    def create_booking(
        self,
        token: str,
        professional_id: str,
        service_id: str,
        start_time: datetime,
        end_time: datetime,
    ) -> dict[str, Any]:
        """Crea una reserva. El backend valida disponibilidad y horario."""
        body = {
            "professionalId": professional_id,
            "serviceId": service_id,
            "startTime": start_time.strftime("%Y-%m-%dT%H:%M:%S"),
            "endTime": end_time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        response = self._client.post(
            f"{self.base_url}/reservas",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise _error_from(response)

        return response.json()

    def cancel_booking(
        self, token: str, booking_id: str, reason: Optional[str] = None
    ) -> dict[str, Any]:
        """Cancela una reserva. El backend valida pertenencia y el plazo."""
        body: dict[str, Any] = {}
        if reason:
            body["reason"] = reason[:500]

        response = self._client.patch(
            f"{self.base_url}/reservas/{booking_id}/cancelacion",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise _error_from(response)

        return response.json()


def _error_from(response: httpx.Response) -> ApiError:
    """Convierte una respuesta de error de la API en una excepcion con mensaje."""
    error_code = None
    message = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            error_code = data.get("errorCode")
            message = data.get("message") or ""
            details = data.get("details")
            if isinstance(details, dict) and details:
                extra = "; ".join(f"{k}: {v}" for k, v in details.items())
                message = f"{message} ({extra})" if message else extra
    except ValueError:
        message = response.text.strip()

    if not message:
        message = f"El servidor respondió {response.status_code}."

    log.warning("error de la API: %s %s", response.status_code, message)
    return ApiError(response.status_code, message, error_code)
