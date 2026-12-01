"""
Punto de entrada del bot de Telegram.

    python -m bot            # arranca el bot
    python -m bot --check    # solo comprueba la configuracion y la API

La configuracion se lee del entorno:

    TELEGRAM_BOT_TOKEN   token que entrega @BotFather (obligatorio)
    BOOKLY_API_URL       base de la API (por defecto http://127.0.0.1:18080/api/v1)
    BOOKLY_TIMEOUT       timeout de las llamadas HTTP en segundos
    LOG_LEVEL            nivel de log (INFO, DEBUG…)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .api import DEFAULT_BASE_URL, BooklyApi
from .handlers import build_application

log = logging.getLogger("bot")


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    # httpx loguea la URL completa de cada peticion, y en las llamadas a la API
    # de Telegram esa URL lleva el token del bot. A nivel INFO el token queda
    # escrito en el log en texto plano.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram.ext.Application").setLevel(logging.WARNING)


def _token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "Falta TELEGRAM_BOT_TOKEN.\n"
            "Pedile el token a @BotFather con /newbot y exportalo:\n"
            "  export TELEGRAM_BOT_TOKEN='123456:ABC-DEF...'"
        )
    return token


def check(api: BooklyApi) -> int:
    """Comprueba que la API responde. No necesita token de Telegram."""
    try:
        token = api.login(
            os.environ.get("CHECK_EMAIL", ""),
            os.environ.get("CHECK_PASSWORD", ""),
        )
    except Exception as exc:  # noqa: BLE001 - aqui solo se informa
        print(f"La API respondio con error: {exc}")
        return 1
    print(f"API OK. Token de {len(token)} caracteres.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot de reservas BOOKLY")
    parser.add_argument(
        "--check", action="store_true", help="solo comprueba la API y sale"
    )
    args = parser.parse_args(argv)

    _configure_logging(os.environ.get("LOG_LEVEL", "INFO"))

    base_url = os.environ.get("BOOKLY_API_URL", DEFAULT_BASE_URL)
    timeout = float(os.environ.get("BOOKLY_TIMEOUT", "15"))

    with BooklyApi(base_url=base_url, timeout=timeout) as api:
        if args.check:
            return check(api)

        token = _token()
        application, bot = build_application(token, api)

        log.info("bot arrancado; API en %s", base_url)
        log.info("sesiones activas: %d", len(bot.sessions))
        application.run_polling(drop_pending_updates=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
