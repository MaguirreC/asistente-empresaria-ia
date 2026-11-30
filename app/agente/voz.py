"""Notas de voz: de audio a texto con Amazon Transcribe Streaming.

La nota de voz se convierte en texto y desde ahí sigue el mismo camino que un
mensaje escrito (`nucleo.responder`). Se usa la versión *streaming* y no la
de trabajos por lotes: no hace falta subir el audio a S3 (no se guarda en
ningún lado) y responde en uno o dos segundos (probado: una nota de 6,3 s se
transcribió en 2,2 s, con los números ya en cifras: "al 4521", "2000 pesos").

Formato: **WAV PCM de 16 bits, mono**, entre 8 y 48 kHz. Es lo que graba el
front con Web Audio. Ogg/Opus (las notas de WhatsApp, que Transcribe acepta
directo) se agrega en la fase de WhatsApp: aquí no hay cómo probarlo todavía.

Permiso de IAM necesario: `transcribe:StartStreamTranscription`.
"""
import asyncio
import io
import logging
import re
import wave

from app.agente import numeros_hablados
from app.config import settings

logger = logging.getLogger(__name__)

# Trozos de audio que se le mandan a Transcribe. No se espera entre trozos:
# la nota ya está completa, no es un micrófono en vivo.
_TAMANO_TROZO = 8192

MENSAJE_NO_SE_ENTENDIO = (
    "No logré entender la nota de voz. ¿Puedes repetirla, hablando un poco más "
    "cerca del micrófono, o escribirme tu mensaje?"
)


# Deformaciones de nombres del negocio que Transcribe produce aun con el
# vocabulario personalizado (probado con voces de Polly y con una persona:
# "chontico" salió "Cantico", "Chonico", "Contico", "Chontigo"). Solo van
# las que no son palabras del español: "chico" (otra deformación real de
# "chontico") es una palabra común y la interpreta el agente.
_CORRECCIONES: tuple[tuple[re.Pattern, str], ...] = (
    # "Centico": nota de voz real del 30 nov 2026.
    (re.compile(r"\b(?:chonico|chontigo|chonontigo|chonontico|contico|cantico|centico|chontico)\b",
                re.I), "Chontico"),
    # "cónico" sí es palabra: solo se corrige pegado a una jornada ("conico
    # día", visto en una prueba real).
    (re.compile(r"\bc[oó]nico(?=\s+(?:d[ií]a|noche)\b)", re.I), "Chontico"),
    # "un balo tolatorio" = "un Baloto aleatorio" (prueba real).
    (re.compile(r"\bbalo\s?tolatorio\b", re.I), "Baloto aleatorio"),
    (re.compile(r"\bbalo\s+to\b", re.I), "Baloto"),
    (re.compile(r"\bastro\s?sol\b", re.I), "Astro Sol"),
    (re.compile(r"\bastro\s?luna\b", re.I), "Astro Luna"),
    (re.compile(r"\bdouble\s+play\b", re.I), "Doble Play"),
)
# El vocabulario devuelve sus frases con guion ("Chontico-Día"). Solo entre
# letras: "1-2" o una fecha no se tocan.
_GUION_DE_FRASE = re.compile(r"(?<=[^\W\d_])-(?=[^\W\d_])")


def corregir(texto: str) -> str:
    texto = _GUION_DE_FRASE.sub(" ", texto)
    for patron, correcto in _CORRECCIONES:
        texto = patron.sub(correcto, texto)
    # "el doce treinta y ocho" → "el 1238": Transcribe a veces deja en
    # palabras el número dicho de a dos (`numeros_hablados.py`).
    return numeros_hablados.convertir(texto)


class VozError(Exception):
    """El audio no se pudo transcribir. El mensaje se le puede mostrar a la
    persona."""


def _pcm_de_wav(audio: bytes) -> tuple[bytes, int]:
    """(muestras PCM, frecuencia) de un WAV, o VozError si no sirve."""
    try:
        with wave.open(io.BytesIO(audio)) as w:
            canales, ancho, frecuencia = w.getnchannels(), w.getsampwidth(), w.getframerate()
            cuadros = w.getnframes()
            pcm = w.readframes(cuadros)
    except (wave.Error, EOFError) as e:
        raise VozError("El audio no es un WAV válido.") from e
    if canales != 1 or ancho != 2:
        raise VozError("El audio debe ser WAV mono de 16 bits.")
    if not 8000 <= frecuencia <= 48000:
        raise VozError("La frecuencia del audio debe estar entre 8 y 48 kHz.")
    segundos = cuadros / frecuencia
    if segundos > settings.agente_voz_max_segundos:
        raise VozError(
            f"La nota de voz puede durar hasta {settings.agente_voz_max_segundos} "
            "segundos. Intenta con una más corta."
        )
    if segundos < 0.3:
        raise VozError(MENSAJE_NO_SE_ENTENDIO)
    return pcm, frecuencia


async def _transcribir_pcm(pcm: bytes, frecuencia: int, vocabulario: str) -> str:
    # Import diferido: si el paquete faltara, el resto del agente funciona.
    from amazon_transcribe.client import TranscribeStreamingClient
    from amazon_transcribe.handlers import TranscriptResultStreamHandler

    class _Juntar(TranscriptResultStreamHandler):
        def __init__(self, salida) -> None:
            super().__init__(salida)
            self.partes: list[str] = []

        async def handle_transcript_event(self, evento) -> None:
            for resultado in evento.transcript.results:
                if not resultado.is_partial and resultado.alternatives:
                    self.partes.append(resultado.alternatives[0].transcript)

    opciones = {"vocabulary_name": vocabulario} if vocabulario else {}
    cliente = TranscribeStreamingClient(region=settings.aws_region)
    stream = await cliente.start_stream_transcription(
        language_code=settings.agente_voz_idioma,
        media_sample_rate_hz=frecuencia,
        media_encoding="pcm",
        **opciones,
    )

    async def enviar() -> None:
        for i in range(0, len(pcm), _TAMANO_TROZO):
            await stream.input_stream.send_audio_event(audio_chunk=pcm[i:i + _TAMANO_TROZO])
        await stream.input_stream.end_stream()

    juntar = _Juntar(stream.output_stream)
    await asyncio.gather(enviar(), juntar.handle_events())
    return " ".join(p.strip() for p in juntar.partes if p.strip())


def transcribir(audio: bytes) -> str:
    """El texto de una nota de voz WAV. Lanza VozError si no se pudo.

    Se llama desde un hilo sin bucle de eventos (el generador de la respuesta
    SSE corre en el threadpool de Starlette), así que `asyncio.run` sirve.
    """
    pcm, frecuencia = _pcm_de_wav(audio)
    try:
        crudo = asyncio.run(_transcribir_pcm(pcm, frecuencia, settings.agente_voz_vocabulario))
    except Exception as e:  # SDK de AWS: credenciales, permisos, red…
        if not settings.agente_voz_vocabulario:
            logger.exception("Falló Amazon Transcribe")
            raise VozError(_MENSAJE_FALLO) from e
        # Puede ser el vocabulario (no existe en esta cuenta o región, o se
        # está actualizando): mejor transcribir sin él que no responder.
        logger.exception("Falló Transcribe con el vocabulario %s; se reintenta sin él",
                         settings.agente_voz_vocabulario)
        try:
            crudo = asyncio.run(_transcribir_pcm(pcm, frecuencia, ""))
        except Exception as e2:
            logger.exception("Falló Amazon Transcribe")
            raise VozError(_MENSAJE_FALLO) from e2
    if not crudo:
        raise VozError(MENSAJE_NO_SE_ENTENDIO)
    texto = corregir(crudo)
    logger.info("Nota de voz transcrita (%.1f s): %r -> %r",
                len(pcm) / 2 / frecuencia, crudo, texto)
    return texto


_MENSAJE_FALLO = (
    "No pude procesar la nota de voz en este momento. ¿Puedes escribirme tu mensaje?"
)
