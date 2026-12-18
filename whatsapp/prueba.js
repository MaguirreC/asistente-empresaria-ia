/**
 * Prueba del puente sin Meta: un proveedor simulado imprime lo que se le
 * enviaría a la persona por WhatsApp. Necesita el servicio corriendo
 * (`FACIBOT_API_URL`) con la misma `WHATSAPP_CONECTOR_KEY`.
 *
 *   node --env-file=.env prueba.js "hazme un chance de 2 mil al 1238"
 *   node --env-file=.env prueba.js --voz nota.ogg
 *
 * Cada corrida usa un teléfono de prueba nuevo (conversación nueva), salvo
 * que se pase `--telefono 57300...` para seguir una conversación.
 */
import { readFile } from 'node:fs/promises'
import { atender } from './puente.js'

const args = process.argv.slice(2)
const opcion = (nombre) => {
    const i = args.indexOf(nombre)
    return i >= 0 ? args.splice(i, 2)[1] : undefined
}
const telefono = opcion('--telefono') ?? `5799${Date.now().toString().slice(-8)}`
const voz = opcion('--voz')

const provider = {
    sendText: async (to, texto) => console.log(`\n→ ${to} (texto):\n${texto}`),
    sendAudio: async (to, ruta) => {
        const audio = await readFile(ruta)
        console.log(`\n→ ${to} (nota de voz): ${audio.length} bytes, empieza con ${audio.subarray(0, 4)}`)
    },
}

console.log(`Teléfono de prueba: ${telefono}`)
const entrada = voz
    ? { audio_base64: (await readFile(voz)).toString('base64'), formato: 'ogg' }
    : { mensaje: args.join(' ') }
await atender(provider, telefono, entrada)
