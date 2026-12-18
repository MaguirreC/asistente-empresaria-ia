# Conector de WhatsApp de Facibot

Puente entre WhatsApp (API oficial de Meta, con [BuilderBot](https://builderbot.app))
y el agente del servicio Python. No tiene flujos ni lógica de negocio: recibe
el mensaje, llama a `POST /v2/whatsapp/mensaje` y devuelve la respuesta.

```
WhatsApp ── webhook de Meta ──> app.js (BuilderBot) ──> puente.js ──> POST /v2/whatsapp/mensaje
                                                                        (conversación wa:<teléfono>)
```

- **Texto** → se responde con texto (negritas en formato de WhatsApp).
- **Nota de voz** (Ogg/Opus) → el servicio la transcribe con Amazon
  Transcribe y responde con texto y con una nota de voz (Polly, Ogg/Opus).
- **Botones de la web** (`navegacion`) → se mandan como enlaces a
  www.facilisimo.co.
- **Pago**: no existe por WhatsApp. El agente lo dice (sabe que está en
  WhatsApp por el `contexto_del_turno`) y la compra armada **no** pasa al
  carrito de la web. Falta definir cómo llevarla (pendiente de negocio).
- Imágenes, documentos, ubicación y contactos → se pide texto o audio.

## Seguridad

La conversación se identifica por el teléfono, así que `/v2/whatsapp/mensaje`
exige la cabecera `X-Conector-Key` = `WHATSAPP_CONECTOR_KEY` del servicio
(sin esa variable el endpoint responde 503). `/v2/chat` (la web) sigue
aceptando solo ids `web:…`.

## Correr en local

```bash
cd whatsapp
npm install
cp .env.example .env      # y llenarlo
npm start
```

El servicio Python necesita `WHATSAPP_CONECTOR_KEY` en su `.env` (la misma
clave) y `AGENTE_ACTIVO=true`.

**Probar sin Meta** (proveedor simulado, imprime lo que se enviaría):

```bash
node --env-file=.env prueba.js "hazme un chance de 2 mil al 1238 en chontico noche"
node --env-file=.env prueba.js --voz nota.ogg
node --env-file=.env prueba.js --telefono 5799000111 "quiero pagar"   # sigue esa conversación
```

`app.js` (BuilderBot) valida el token de Meta al arrancar: con uno inválido
o vencido sale con un error corto. Para probarlo de verdad:

1. En la app de Meta "Facibot" > WhatsApp > Configuración de la API, copiar
   el token temporal y el identificador del número de prueba de Meta
   (+1 555 631 8131, el único que envía mientras no haya permiso de
   apuestas), y agregar el celular propio como destinatario de prueba.
2. Exponer el puerto 3008 con una URL pública (p. ej. un túnel) y ponerla en
   Webhook: `https://<url>/webhook`, con `META_VERIFY_TOKEN` como token de
   verificación, suscrito a `messages`.

## Estado (17 dic 2026)

- Probado en local contra el servicio: texto, compra, "quiero pagar", nota
  de voz Ogg/Opus de entrada y de salida, enlaces.
- **Sin probar con Meta**: falta un token real. Y los números de Facilísimo
  siguen bloqueados por el permiso de "Apuestas y juegos online" (error
  130497, ver `RESUMEN_SESION.md`, "WhatsApp: caso con Meta"): con ellos
  no se puede responder a clientes hasta que Meta lo apruebe.
- Debe usar la WABA directa (2227324817850382). La de AWS
  (1066579633093017) la administra End User Messaging y no sirve con el
  proveedor de Meta de BuilderBot.
- No está desplegado. Es un servicio Node aparte que necesita una URL
  pública para el webhook.
