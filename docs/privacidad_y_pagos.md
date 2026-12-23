# Privacidad de identidad y pagos duplicados en TEO

Reglas vigentes y pendientes acordados. El código manda: `enrollment_flow.py`, `payment_guard.py`, `main.py`.

## 1. Aviso de privacidad antes de pedir INE y selfie

- TEO **siempre** manda el aviso (`enrollment_flow.PRIVACY_NOTICE`) antes de pedir la INE o la selfie, en todos los
  caminos de alta: aspirante que paga su propia alta, invitado de un patrocinador (texto) y flujo anterior.
- El aviso explica para qué se usan las fotos (validar identidad y activar el alta), que no se hará mal uso de la
  información, que solo las revisa el equipo de altas, el número oficial de TEO y que nunca se piden contraseñas,
  códigos de verificación, NIP ni datos de tarjeta.
- **Texto legal oficial:** cuando I'AM defina su aviso de privacidad formal (LFPDPPP), pon su enlace en la variable
  `PRIVACY_NOTICE_URL` de Railway. Se agrega solo al final del aviso, sin tocar código.
- Si llega una foto de identidad **antes** de que la persona haya recibido el aviso, TEO **no la guarda**: le manda
  el aviso y le pide reenviarla.
- Si el aspirante lleva más de 24 h sin escribir cuando Control confirma su pago, el aviso y la solicitud de INE se
  guardan (en ese orden) y le llegan en cuanto responda, como los demás avisos a clientes.

### Pendiente en Meta: plantilla `teo_alta_socio`

Es el primer mensaje al invitado de un patrocinador. Su texto vive en Meta, así que el aviso no puede ir antes.
Mientras tanto, TEO no guarda fotos hasta mandar el aviso. Lo recomendado es ajustar el texto en WhatsApp Manager para
que **no pida la INE de entrada** y volver a mandarla a aprobación (categoría UTILITY, es_MX, mismos 2 parámetros):

> Hola {{1}}, {{2}} solicitó tu alta como socio de I'AM. Responde a este mensaje para continuar; antes de pedirte
> cualquier documento te explicaremos cómo protegemos tus datos.

`{{1}}` nombre de pila del invitado, `{{2}}` nombre del patrocinador. El código no cambia: manda los mismos parámetros.

## 2. Retención mínima de fotos de INE y selfie

- TEO no guarda las imágenes: solo la referencia de Meta (`ine_media_id`, `face_media_id`) para mandarlas a revisión.
- Cada 6 h se borran esas referencias de las altas **cerradas** (activadas o rechazadas) o **abandonadas** sin
  movimiento en `INE_RETENTION_DAYS` días (30 por defecto). Nunca se tocan las altas en revisión. Queda la fecha en
  `identity_purged_at` y en logs solo el número de altas limpiadas.
- **Borrado manual pendiente del equipo:** las fotos que TEO reenvía a Belén y Yeni quedan en sus chats de WhatsApp;
  deben borrarlas al cerrar cada alta. Meta conserva los archivos recibidos solo por un tiempo limitado.

## 3. Pagos duplicados

- TEO detecta: el mismo comprobante (imagen o referencia bancaria) en otro pedido, otro comprobante cuando el pedido
  ya tiene uno en revisión, el comprobante de productos reutilizado para pagar el envío, y otro pago poco después de
  que el pedido ya quedó autorizado.
- Nunca se manda dos veces a Control ni se autoriza solo. Al cliente se le dice que no hace falta volver a pagar.
- **Alerta a Araceli** (`ARACELI_PHONE`): #pedido, nombre, estado, monto esperado, motivo y últimos 4 dígitos de la
  referencia, sin teléfonos. Respeta su horario y Modo Comida; una alerta por pedido y motivo cada 30 min.
- **Pregunta con botones a Control:** con cada comprobante, TEO pregunta "¿Aceptas el pago de Marta López
  (pedido 12)?" con producto y monto a buscar en el banco, y botones **Sí, lo acepto** / **No lo acepto**. Con
  "No" pregunta el motivo (No llegó el depósito / Monto no coincide / Otro motivo); nada se rechaza sin motivo.
  Un "sí" o "no" escrito responde la última pregunta. Si otra persona de Control ya resolvió el pago, el botón
  viejo no cambia nada. Si Meta no acepta botones, la pregunta sale como texto con las opciones.
- **Corroboración obligatoria:** en un posible duplicado la pregunta cambia: "Su comprobante es igual al de Ana
  Pérez (pedido 9, ya autorizado)… ¿entraron DOS depósitos distintos?" con botones **Sí, entraron dos** (autoriza)
  / **No, solo hay uno** (rechaza como comprobante repetido). Un "confirmado" escrito no basta: TEO vuelve a hacer
  la pregunta.
- **Pendiente (idea acordada):** sumar respaldo/escalamiento a Benjamín si Araceli no responde la alerta.
