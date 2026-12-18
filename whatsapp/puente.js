/**
 * El puente con el agente, sin BuilderBot: se puede probar con un proveedor
 * simulado (`prueba.js`). `provider` solo necesita `sendText` y `sendAudio`.
 */
import { randomUUID } from 'node:crypto'
import { unlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

export const env = (nombre, porDefecto) => {
    const valor = process.env[nombre] ?? porDefecto
    if (valor === undefined || valor === '') throw new Error(`Falta la variable de entorno ${nombre}`)
    return valor
}

export const API_URL = env('FACIBOT_API_URL').replace(/\/$/, '')
const CONECTOR_KEY = env('WHATSAPP_CONECTOR_KEY')
const WEB_URL = env('FACILISIMO_WEB_URL', 'https://www.facilisimo.co')
// Un turno del agente con herramientas tarda unos segundos; con nota de voz,
// algo más (transcribir + responder + sintetizar).
const TIMEOUT_MS = Number(env('FACIBOT_TIMEOUT_MS', '90000'))
// Límite de WhatsApp por mensaje de texto: 4.096 caracteres.
const MAX_TEXTO = 4000

export const MENSAJE_FALLO =
    'Tuvimos un inconveniente atendiendo tu mensaje. Intenta de nuevo en unos minutos.'
export const MENSAJE_SOLO_TEXTO =
    'Por ahora puedo atender mensajes de texto y notas de voz. Escríbeme o mándame un audio con lo que necesitas.'
// El pago no se puede hacer dentro de WhatsApp. Mientras se define cómo
// llevar el carrito a la web, se dice tal cual (sin prometer que la compra
// armada aparece allá).
const MENSAJE_PAGO =
    `El pago todavía no está disponible por WhatsApp. Puedes hacer tu compra en ${WEB_URL}`

// Pantallas de la web a las que el agente puede mandar (evento
// `navegacion`). En WhatsApp no hay botones: se mandan como enlace. Copia de
// `navegacion-map.service.ts` del front de ventas; un módulo que no esté
// aquí no se envía.
const RUTAS = {
    registro: '/registro', ingreso: '/login', login: '/login', iniciar_sesion: '/login',
    pqrs: '/pqrs', saldo: '/saldo', resultados: '/resultados', historial: '/historial-ventas',
    perfil: '/perfil', chance: '/chance', super_chance: '/super-chance', betplay: '/betplay',
    astro: '/astro', baloto: '/baloto/jugar', miloto: '/baloto/miloto', loteria: '/loteria',
    chance_millonario: '/chance-millonario', doble_play: '/doble-play', recarga: '/recarga',
    paquete: '/paquete', recaudo: '/recaudo',
}

export function enlaces(navegacion = []) {
    return navegacion
        .filter((n) => RUTAS[n?.modulo])
        .map((n) => `${n.etiqueta || 'Ir a Facilísimo'}: ${WEB_URL}${RUTAS[n.modulo]}`)
}

/** Los turnos de un mismo número van en fila: si la persona manda dos
 * mensajes seguidos, el segundo espera al primero (comparten conversación). */
const filas = new Map()
export function enFila(telefono, tarea) {
    const anterior = filas.get(telefono) ?? Promise.resolve()
    const actual = anterior.then(tarea, tarea)
    filas.set(telefono, actual)
    actual.finally(() => {
        if (filas.get(telefono) === actual) filas.delete(telefono)
    })
    return actual
}

async function preguntarAlAgente(cuerpo) {
    const respuesta = await fetch(`${API_URL}/v2/whatsapp/mensaje`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Conector-Key': CONECTOR_KEY },
        body: JSON.stringify(cuerpo),
        signal: AbortSignal.timeout(TIMEOUT_MS),
    })
    if (!respuesta.ok) {
        throw new Error(`El agente respondió ${respuesta.status}: ${(await respuesta.text()).slice(0, 300)}`)
    }
    return respuesta.json()
}

function partes(texto) {
    const salida = []
    let resto = texto
    while (resto.length > MAX_TEXTO) {
        // Se corta en el último salto de línea antes del límite, si hay.
        let corte = resto.lastIndexOf('\n', MAX_TEXTO)
        if (corte < MAX_TEXTO / 2) corte = MAX_TEXTO
        salida.push(resto.slice(0, corte).trim())
        resto = resto.slice(corte)
    }
    if (resto.trim()) salida.push(resto.trim())
    return salida
}

async function mandarNotaDeVoz(provider, telefono, base64) {
    // `sendAudio` sube un archivo; con extensión .ogg no lo convierte (el
    // servicio ya lo genera en Ogg/Opus, el formato de nota de voz).
    const ruta = join(tmpdir(), `facibot-${randomUUID()}.ogg`)
    await writeFile(ruta, Buffer.from(base64, 'base64'))
    try {
        await provider.sendAudio(telefono, ruta)
    } finally {
        await unlink(ruta).catch(() => {})
    }
}

export async function atender(provider, telefono, entrada) {
    let datos
    try {
        datos = await preguntarAlAgente({ telefono, ...entrada })
    } catch (error) {
        console.error(`[facibot] ${telefono}:`, error.message)
        await provider.sendText(telefono, MENSAJE_FALLO)
        return
    }
    for (const parte of partes(datos.texto ?? '')) {
        await provider.sendText(telefono, parte)
    }
    if (datos.audio?.base64) {
        try {
            await mandarNotaDeVoz(provider, telefono, datos.audio.base64)
        } catch (error) {
            // El texto ya llegó: sin audio no se pierde nada.
            console.error(`[facibot] ${telefono}: no se pudo mandar el audio:`, error.message)
        }
    }
    const lineas = enlaces(datos.navegacion)
    if (lineas.length) {
        await provider.sendText(telefono, lineas.join('\n'))
    }
    if (datos.pago) {
        await provider.sendText(telefono, MENSAJE_PAGO)
    }
}

