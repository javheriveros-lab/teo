---
name: teo-whatsapp
description: Conectar, diagnosticar, probar y operar el canal de WhatsApp Business de TEO (variables, número/Cloud API, webhook, firma HMAC, plantillas, envíos de prueba, webhooks simulados). Usar cuando el usuario pida revisar si WhatsApp/TEO está bien conectado, por qué no llegan o no salen mensajes, el estado de plantillas, mandar una prueba o simular un mensaje.
---

# Operación del canal de WhatsApp de TEO

Herramienta única: `python tools/teo_whatsapp.py <comando>` (lee `.env`, nunca imprime secretos ni teléfonos
completos). Es ligera: un proceso corto por comando, sin servidor MCP residente.

## Orden recomendado de diagnóstico

1. `env`: variables requeridas/recomendadas, formatos y vacías peligrosas. Sin red.
2. `meta`: solo lectura contra la Graph API: número (Cloud API, calidad, nombre), app suscrita a la WABA
   (webhook) y cada plantilla del código (debe existir en `es_MX` y estar APPROVED).
3. `verify` y `simulate --text "..."` contra el servidor LOCAL (`uvicorn main:app --port 8000` con
   `DB_DIR` de pruebas). `simulate` firma con `WHATSAPP_APP_SECRET` igual que Meta.
4. `send --to <número> --text|--template ... [--dry-run]`: envío REAL. Solo a `TEO_TEST_NUMBERS` o al equipo.

## Reglas

- `send` es una acción hacia afuera: confirma con el usuario el número y el texto antes de enviar sin `--dry-run`.
  Nunca uses `--confirmo-cliente` ni `--permitir-remoto` sin que el usuario lo pida explícitamente.
- No cambies en Meta (plantillas, registro, suscripciones) ni en Railway: solo diagnostica y explica el paso.
- No hagas commit, push ni deploy sin pedido explícito.
- No toques la lógica de negocio de TEO (filtro de acceso, `MAX_MENSAJES_ORIENTACION`, horarios, Modo Comida,
  cotizaciones a Armando, remisiones, comisiones, memoria, guía del equipo). Este canal solo transporta.
- Tras cambiar código: `python -m unittest discover -s tests -v` y `python tools/audit.py`.

## Errores frecuentes de Meta

| Código | Significado | Acción |
|---|---|---|
| 190 | token vencido/ inválido | token permanente de usuario del sistema |
| 131047 | >24 h sin mensaje del usuario | usar plantilla aprobada |
| 132001 | plantilla no existe en ese idioma | crearla/aprobarla en `es_MX` |
| 132000 | nº de parámetros distinto | revisar `{{n}}` de la plantilla |
| 131030 | destinatario no permitido (modo prueba) | agregarlo en Meta o pasar a producción |

Logs en Railway: `Canal WhatsApp LISTO/CON ERRORES` al arrancar, `Aviso de estado de WhatsApp: ...` y
`Entrega fallida en WhatsApp: <código>` para fallos de entrega.
