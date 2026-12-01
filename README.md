# BOOKLY — Bot de Telegram para cancelar reservas

Bot que permite a los clientes de BOOKLY **reservar, ver y cancelar sus citas**
desde Telegram, sin abrir la web.

El bot **no modifica la API**: la consume. Se apoya en tres endpoints que el
backend ya expone, así que no hace falta tocar nada del servidor.

| Endpoint | Para qué lo usa el bot |
|---|---|
| `POST /api/v1/auth/login` | Autenticar al cliente y obtener su token JWT |
| `GET /api/v1/servicios` | Catálogo de servicios activos |
| `GET /api/v1/servicios/{id}/profesionales` | Profesionales que ofrecen el servicio |
| `GET /api/v1/disponibilidad` | Franjas libres de un profesional |
| `POST /api/v1/reservas` | Crear la reserva |
| `GET /api/v1/reservas/cliente/historial` | Listar las reservas del cliente |
| `PATCH /api/v1/reservas/{id}/cancelacion` | Cancelar una reserva |

Las reglas de negocio (a quién pertenece una reserva, si se puede cancelar,
cuántas horas de antelación hacen falta) **las decide el backend**. El bot
solo traduce la conversación y muestra el mensaje que le llega.

## Comandos

| Comando | Qué hace |
|---|---|
| `/start` | Mensaje de bienvenida |
| `/reservar` | Agenda una cita: servicio → profesional → día → hora → confirmar |
| `/horarios` | Ver los horarios de una fecha concreta |
| `/reservas` | Lista las próximas citas del cliente |
| `/cancelar` | Lista las citas cancelables con botones |
| `/salir` | Cierra la sesión del chat |

El flujo de reserva es de seis pasos, todos con botones:

1. **Servicio** — el catálogo con su duración.
2. **Profesional** — los que ofrecen ese servicio.
3. **Día** — un botón por día con la cantidad de horas libres.
4. **Hora** — las franjas de ese día, con un botón para volver a la lista de días.
5. **Confirmación** — el detalle de la cita antes de crearla.
6. **Listo** — la reserva creada.

Para consultar los horarios de una fecha sin agendar:

```
/horarios                 → los días con horas libres
/horarios 2026-12-08      → las horas de ese día
/horarios 08/12           → lo mismo, con el formato corto
```

Si la cita queda a menos de 2 horas, el bot avisa antes de confirmar: el
backend exige ese margen para poder cancelarla después, y conviene saberlo
antes y no después.

La primera vez, el bot pide correo y contraseña. Después guarda el token en
memoria (hasta que caduca, una hora) y ya no vuelve a pedirlos.

## Puesta en marcha

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

export TELEGRAM_BOT_TOKEN='123456:ABC-DEF...'
export BOOKLY_API_URL='http://127.0.0.1:18080/api/v1'

python -m bot
```

Para pedir el token, habele con [@BotFather](https://t.me/BotFather) y usá el
comando `/newbot`.

### Comprobar la API sin Telegram

```bash
export CHECK_EMAIL='cliente.maria@bookly.local'
export CHECK_PASSWORD='Client123!Pass'
python -m bot --check
```

## Configuración

| Variable | Obligatoria | Por defecto | Para qué |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | sí | — | Token de @BotFather |
| `BOOKLY_API_URL` | no | `http://127.0.0.1:18080/api/v1` | Base de la API |
| `BOOKLY_TIMEOUT` | no | `15` | Timeout de las llamadas HTTP (segundos) |
| `LOG_LEVEL` | no | `INFO` | Nivel de log |

Copiá `.env.example` como referencia; el archivo `.env` no se sube al
repositorio.

## Estructura

```text
bot-telegram-reservas/
├── bot/
│   ├── __init__.py
│   ├── __main__.py      # punto de entrada y configuración
│   ├── api.py           # cliente de la API de BOOKLY
│   ├── handlers.py      # conversación de Telegram
│   └── sessions.py      # sesiones (tokens) en memoria
├── tests/
│   ├── test_api.py          # contrato con la API (HTTP simulado)
│   ├── test_format.py       # formato de mensajes y sesiones
│   ├── test_conversation.py # flujo de autenticación
│   ├── test_booking_flow.py # flujo de reserva
│   ├── test_horarios.py     # consulta de horarios por fecha
│   └── test_flujo_telegram.py # recorrido completo y botones
├── .env.example
└── pyproject.toml
```

## Tests

```bash
pip install -e ".[dev]"
pytest
```

Los tests no tocan la red: el transporte HTTP se simula con
`httpx.MockTransport`, así que verifican el contrato (URL, parámetros, cuerpo
y manejo de errores) sin depender del backend.

## Decisiones

- **El token vive en memoria, no en disco.** Si el proceso se reinicia, cada
  usuario se autentica otra vez. Es preferible a guardar contraseñas.
- **Los errores se muestran tal cual.** Si el backend responde "la reserva
  debe cancelarse con al menos 120 minutos de anticipación", el bot dice
  exactamente eso.
- **El bot no filtra por su cuenta.** Si una reserva es de otro cliente, la
  API responde 404 ("Reserva no encontrada") y el bot lo muestra como tal:
  las reservas ajenas son indistinguibles de las inexistentes, a propósito.
- **El texto que viene del backend se escapa** antes de mandarlo con
  `parse_mode=HTML`, para que un "&" en un nombre de servicio no rompa el
  formato del mensaje.
- **La duración la decide el catálogo, no el bot.** Al confirmar se calcula el
  fin de la cita con la duración del servicio, que es lo que el backend
  valida.

## Requisitos

- Python 3.11 o superior
- El backend de BOOKLY accesible (por defecto en `http://127.0.0.1:18080`)
