# Reporte Detallado de Bugs — Bot de Telegram BOOKLY

**Proyecto:** Bookly — Bot de Telegram (reservas)
**Módulo:** `bot-telegram-reservas`
**Fecha:** 2026-12-01
**Origen:** prueba manual del flujo de reserva (1 de diciembre, 01:05–01:22) + prueba de humo contra la API real
**Pruebas ejecutadas:** 60 unitarias (60 PASS) + 1 prueba de humo end-to-end contra la API real (PASS)
**Bugs detectados:** 7 (1 crítico, 2 altos, 3 medios, 1 bajo) — 7 corregidos

> Cada bug está en formato listo para crear como Work Item. Los pasos de reproducción están escritos en lenguaje simple, sin comandos técnicos.

---

## Resumen

| ID | Severidad | Componente | Estado | Effort |
|----|-----------|-----------|--------|--------|
| BOT-01 | CRÍTICA | Flujo de reserva | **Corregido** | 4-6h |
| BOT-02 | ALTA | Manejo de errores | **Corregido** | 2-3h |
| BOT-03 | ALTA | Seguridad / logs | **Corregido** | 1h |
| BOT-04 | MEDIA | Catálogo de servicios | **Corregido** | 2-3h |
| BOT-05 | MEDIA | Interfaz de botones | **Corregido** | 1-2h |
| BOT-06 | MEDIA | Datos de prueba (E2E) | **Corregido** (frontend) | 2-4h |
| BOT-07 | BAJA | Confirmación de reserva | **Corregido** | 1h |

**Total estimado:** 13-20 horas-persona

**Bug raíz de la sesión del 1 de diciembre:** BOT-01. Todo lo demás son síntomas secundarios o problemas de calidad detectados durante la corrección.

---

## BOT-01 — La reserva no avanzaba: el bot se quedaba mudo al elegir el servicio

**Severidad:** CRÍTICA · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/handlers.py`

### Descripción

Al elegir un servicio en el flujo de reserva, el bot no respondía nada. El usuario pulsaba el botón y no aparecía el siguiente paso (profesional). Tampoco se veía ningún mensaje de error: el chat simplemente se quedaba ahí.

Lo mismo pasaba en los dos pasos siguientes (elegir profesional y elegir horario).

### Pasos de reproducción

1. Abrir el chat con el bot y escribir `/reservar`.
2. Escribir el correo y la contraseña de BOOKLY.
3. Cuando aparece la lista de servicios, pulsar cualquiera de los botones.
4. **Resultado esperado:** el bot pregunta con qué profesional se quiere la cita.
5. **Resultado obtenido:** no pasa nada. Ningún mensaje, ningún error.

### Causa raíz

Telegram admite como máximo **64 bytes** en el dato que se manda por debajo de cada botón. El bot metía los identificadores del servicio y del profesional (que en la base de datos son UUID de 36 caracteres) dentro de ese dato:

| Botón | Datos empaquetados | Tamaño | Límite |
|---|---|---|---|
| Elegir servicio | `svc:` + UUID | 40 bytes | OK |
| Elegir profesional | `prof:` + UUID + `:` + UUID | **78 bytes** | Excede |
| Elegir horario | `slot:` + UUID + `:` + UUID + `:` + fecha | **98 bytes** | Excede |
| Confirmar | `ok:` + UUID + `:` + UUID + `:` + fecha | **96 bytes** | Excede |

Cuando el bot intentaba crear los botones de profesional (y los de horario y de confirmar), Telegram los rechazaba porque el dato era demasiado largo. La excepción se tragaba el error y el usuario se quedaba sin respuesta: el chat parecía colgado.

### Solución

El dato del botón ahora lleva solo un **número de posición** (`svc:3`, `prof:1`, `slot:2`) y el identificador real se guarda en el estado de la conversación del chat, que el bot conserva entre mensajes. Todos los botones quedaron en **6 bytes o menos**.

Además, el estado (servicio, profesional y horario elegidos) se limpia al empezar una reserva nueva y al cancelarla, para que una conversación anterior no contamine la siguiente.

### Criterio de aceptación

- Ningún botón del bot supera los 64 bytes.
- El flujo recorre los cinco pasos (servicio → profesional → horario → confirmar → reserva creada) contra la API real.
- Al elegir un servicio, el bot responde siempre, aunque el estado se haya perdido.

### Evidencia

```
[ok] paso 1 servicio: 12 botones, callback_data max 6 bytes
[ok] paso 2 profesional: 1 botones, callback_data max 6 bytes
[ok] paso 3 horario: 6 botones, callback_data max 6 bytes
[ok] paso 4 confirmacion: botones ['ok', 'no'] (2 bytes)
[ok] paso 5 reserva creada: Reserva confirmada. (reservas del cliente: 35 -> 36)
[ok] reserva de prueba cancelada (cd13ed66-2923-47fa-8b39-d469b990e2e9)
```

Prueba de regresión: `tests/test_flujo_telegram.py` (10 pruebas nuevas).

---

## BOT-02 — Un botón viejo dejaba al bot sin respuesta

**Severidad:** ALTA · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/handlers.py`

### Descripción

Si el usuario pulsaba un botón de una conversación anterior (por ejemplo, el botón de cancelar una cita de hace una hora) el bot no respondía nada. Peor: una vez que el bot haya fallado así, cualquier mensaje nuevo podía quedar sin respuesta.

### Pasos de reproducción

1. Escribir `/cancelar` para ver las citas cancelables.
2. Esperar a que el chat tenga otra conversación (o reiniciar el bot).
3. Pulsar el botón "Cancelar" de la cita que quedó en el chat.
4. **Resultado esperado:** el bot explica que la conversación se reinició y que escriba `/cancelar` otra vez.
5. **Resultado obtenido:** el bot no responde nada.

### Causa raíz

El handler separaba el dato del botón con `split(":", 3)` y se quedaba con las cuatro partes. Si el botón no tenía ese formato, la excepción `ValueError` se propagaba y el bot se quedaba mudo. No había ningún manejador de errores global, así que cualquier fallo en un handler era invisible para el usuario.

### Solución

- Los datos de los botones se leen con una función que devuelve "no válido" en vez de reventar.
- Cuando el estado no corresponde al botón, el bot responde: *"La conversación se reinició. Escribí /reservar para empezar de nuevo."*
- Se agregó un manejador de errores global: si algún handler falla, el usuario recibe un aviso y puede reintentar.

### Criterio de aceptación

- Ningún botón, antiguo o malformado, deja al bot sin respuesta.
- Todo error no controlado produce un mensaje para el usuario.

---

## BOT-03 — El token del bot quedaba escrito en el log

**Severidad:** ALTA (seguridad) · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/__main__.py`

### Descripción

El archivo de log del bot contenía el token de Telegram en texto plano, en cada llamada a la API de Telegram.

### Pasos de reproducción

1. Arrancar el bot con el nivel de log por defecto.
2. Abrir el archivo de log.
3. **Resultado esperado:** el log no contiene el token.
4. **Resultado obtenido:** el token aparece completo en cada petición registrada.

### Causa raíz

La librería de HTTP registra la URL completa de cada petición a nivel `INFO`, y en la API de Telegram esa URL es `https://api.telegram.org/bot<TOKEN>/getMe`.

### Solución

El registro de esa librería sube a nivel `WARNING`. El token ya no se escribe en el log.

### Criterio de aceptación

- El token no aparece en ningún archivo de log.

---

## BOT-04 — Los servicios que no cabían en la lista no se podían reservar

**Severidad:** MEDIA · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/handlers.py`

### Descripción

El catálogo tiene 18 servicios, pero `/reservar` solo mostraba los primeros 12 y remetía al usuario a `/servicios` con el mensaje *"Escribí /servicios para ver el catálogo completo"*. El problema es que `/servicios` solo imprimía un listado de texto, sin botones: los seis servicios que quedaban fuera **no se podían reservar de ninguna manera**.

### Pasos de reproducción

1. Escribir `/reservar` y autenticarse.
2. El bot avisa: "Hay 18 servicios; te muestro los primeros 12. Escribí /servicios para ver el catálogo completo".
3. Escribir `/servicios`.
4. **Resultado esperado:** poder elegir cualquier servicio del catálogo.
5. **Resultado obtenido:** aparece la lista como texto, sin ningún botón. Los servicios 13 a 18 no se pueden reservar.

### Solución

`/servicios` ahora muestra el catálogo completo **con botones**, así que cualquier servicio es reservable desde ahí. El estado del flujo se prepara con la lista completa para que el botón pulseado sea el que se use.

### Criterio de aceptación

- Todos los servicios del catálogo se pueden seleccionar y reservar.

---

## BOT-05 — Los botones en una sola fila

**Severidad:** MEDIA (usabilidad) · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/handlers.py`

### Descripción

Los botones de servicios, profesionales y horarios se mandaban todos en una sola fila: hasta doce botones de lado a lado. En el celular esa fila es ilegible y los botones se salen de la pantalla.

### Solución

Los botones se parten en filas de dos, que es lo que se ve bien en un teléfono.

### Criterio de aceptación

- Ninguna fila de botones tiene más de dos botones.

---

## BOT-06 — La suite E2E dejaba servicios de prueba en el catálogo

**Severidad:** MEDIA (datos) · **Estado:** **Corregido** (commit `039c6ee`, en el frontend) · **Componente:** suite E2E del frontend

### Descripción

La prueba E2E del frontend "crear servicio válido redirige al detalle"
(`frontend/tests/e2e/03-admin-services.spec.ts`) crea un servicio **real** en la base
de datos de desarrollo, llamado `E2E Test Service <timestamp>`, y **nunca lo borra**.

Cada corrida de la suite dejaba un servicio basura. Durante la sesión del 1 de
diciembre el catálogo pasó de 15 a 14 servicios en medio de la conversación, lo que
hizo pensar que el bot fallaba.

El bot ya lo filtraba (no muestra los servicios cuyo nombre empieza por "E2E"), pero
la base se seguía ensuciando sola.

### Pasos de reproducción

1. Correr la suite E2E.
2. Consultar el catálogo de servicios.
3. **Resultado esperado:** el catálogo solo tiene servicios reales.
4. **Resultado obtenido:** aparece `E2E Test Service 1796066316951`.

### Solución

La prueba ahora borra el servicio en un `finally`, con el mismo patrón que ya usa
`04-admin-professionals.spec.ts`: primero las tablas hijas (`servicio_recurso` y
`profesional_servicio`) y después `servicios`, por las claves foráneas.

Además se limpió de la base el servicio que ya había quedado.

### Criterio de aceptación

- Tras correr la suite E2E, el catálogo queda igual que antes.
- Estado verificado: **18 servicios reales, 0 de prueba.**

---

## BOT-07 — El botón "Cancelar" de la confirmación no hacía nada

**Severidad:** BAJA · **Estado:** Corregido (commit `cafe684`) · **Componente:** `bot/handlers.py`

### Descripción

En el paso de confirmación, el botón "Cancelar" solo respondía al clic (el círculo azul del botón) pero no escribía ningún mensaje y no limpiaba el estado de la reserva: la conversación quedaba a medias con el servicio, el profesional y el horario guardados.

### Solución

El botón responde *"Listo, no reservé nada. Escribí /reservar cuando quieras."* y limpia el estado del flujo.

---

## Nota de operación (no es un bug, pero explica la sesión del 1 de diciembre)

El bot **carga el código al arrancar**. Durante la prueba de la madrugada el proceso seguía corriendo con la versión anterior del código, y por eso:

- el catálogo mostraba el servicio `E2E Test Service` (el filtro se había agregado después),
- y cancelar una cita devolvía *"No pude cancelar la cita: Se requiere autenticación"* (401): la versión anterior mandaba el objeto de sesión completo en la cabecera en vez del token.

**Regla:** después de tocar `bot/handlers.py` o `bot/api.py` hay que reiniciar el bot. Queda documentado en `COMO-ARRANCAR-BOT.txt`, punto 7.

---

## Cómo reproducir la corrección

```bash
cd bot-telegram-reservas

# 1. Pruebas automaticas (60 en verde)
.venv/bin/python -m pytest -q

# 2. Prueba de humo contra la API real (crea y cancela una reserva de prueba)
set -a && source .env && set +a
.venv/bin/python /tmp/opencode/humo_reserva.py

# 3. Reiniciar el bot con el codigo nuevo
pkill -f "venv/bin/python -m bot"
set -a && source .env && set +a
setsid nohup .venv/bin/python -m bot > /tmp/bookly-bot.log 2>&1 &
```
