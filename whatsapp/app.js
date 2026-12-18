/**
 * Conector de WhatsApp de Facibot (BuilderBot + API oficial de Meta).
 *
 * Solo es un puente: recibe el mensaje de WhatsApp, lo manda al agente
 * (`POST /v2/whatsapp/mensaje` del servicio Python) y devuelve la respuesta.
 * No tiene flujos ni lógica de negocio: todo lo decide el agente, y la
 * conversación la guarda el servicio con el id `wa:<teléfono>`.
 *
 * Variables de entorno: ver `.env.example`.
 */
import { createBot, createFlow, createProvider, addKeyword, MemoryDB, EVENTS } from '@builderbot/bot'
import { MetaProvider } from '@builderbot/provider-meta'
import { API_URL, MENSAJE_FALLO, MENSAJE_SOLO_TEXTO, atender, enFila, env } from './puente.js'

const PORT = Number(env('PORT', '3008'))

const flujoTexto = addKeyword(EVENTS.WELCOME).addAction(async (ctx, { provider }) => {
    const mensaje = (ctx.body ?? '').trim().slice(0, 2000)
    if (!mensaje) return
    await enFila(ctx.from, () => atender(provider, ctx.from, { mensaje }))
})

const flujoVoz = addKeyword(EVENTS.VOICE_NOTE).addAction(async (ctx, { provider }) => {
    await enFila(ctx.from, async () => {
        const audio = await provider.saveBuffer(ctx)
        if (!audio?.length) {
            await provider.sendText(ctx.from, MENSAJE_FALLO)
            return
        }
        await atender(provider, ctx.from, { audio_base64: audio.toString('base64'), formato: 'ogg' })
    })
})

const flujoOtros = addKeyword([EVENTS.MEDIA, EVENTS.DOCUMENT, EVENTS.LOCATION, EVENTS.CONTACTS])
    .addAction(async (ctx, { provider }) => {
        await provider.sendText(ctx.from, MENSAJE_SOLO_TEXTO)
    })

const main = async () => {
    const provider = createProvider(MetaProvider, {
        jwtToken: env('META_JWT_TOKEN'),
        numberId: env('META_NUMBER_ID'),
        verifyToken: env('META_VERIFY_TOKEN'),
        version: env('META_VERSION', 'v22.0'),
    })
    // Credenciales de Meta inválidas o vencidas (el token temporal dura 24 h):
    // un mensaje claro y salir, en vez de un volcado de axios.
    provider.on('error', (error) => {
        const detalle = error?.response?.data?.error?.message ?? error?.message ?? error
        console.error('[facibot] error del proveedor de Meta:', detalle)
        process.exit(1)
    })
    const { httpServer } = await createBot({
        flow: createFlow([flujoTexto, flujoVoz, flujoOtros]),
        provider,
        // Sin estado propio: la conversación la guarda el servicio.
        database: new MemoryDB(),
    })
    httpServer(PORT)
    console.log(`[facibot] conector de WhatsApp escuchando en el puerto ${PORT}, agente en ${API_URL}`)
}

main()
