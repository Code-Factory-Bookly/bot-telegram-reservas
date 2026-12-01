"""
Sesiones de los usuarios del bot.

Cada chat de Telegram tiene su propia sesion contra la API: se guarda el
token JWT hasta que caduca (una hora segun la configuracion del backend) y
mientras tanto el usuario no vuelve a escribir su contrasena.

Los tokens viven solo en memoria: si el proceso se reinicia, cada usuario
tiene que autenticarse otra vez. Es preferible a guardar contrasenas en
disco o en una base de datos.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger(__name__)

# Margen de seguridad: se renueva el token antes de que caduque de verdad.
RENEW_MARGIN_SECONDS = 120


@dataclass
class Session:
    """Sesion activa de un chat."""

    email: str
    token: str
    created_at: float = field(default_factory=time.time)

    @property
    def age(self) -> float:
        return time.time() - self.created_at

    @property
    def is_expired(self) -> bool:
        # El token del backend dura una hora por defecto.
        return self.age >= 3600 - RENEW_MARGIN_SECONDS


class SessionStore:
    """Mapa chat_id -> sesion, en memoria."""

    def __init__(self) -> None:
        self._sessions: dict[int, Session] = {}

    def get(self, chat_id: int) -> Optional[Session]:
        session = self._sessions.get(chat_id)
        if session is None:
            return None
        if session.is_expired:
            log.info("sesion expirada del chat %s", chat_id)
            self.clear(chat_id)
            return None
        return session

    def set(self, chat_id: int, email: str, token: str) -> Session:
        session = Session(email=email, token=token)
        self._sessions[chat_id] = session
        return session

    def clear(self, chat_id: int) -> None:
        self._sessions.pop(chat_id, None)

    def __len__(self) -> int:
        return len(self._sessions)
