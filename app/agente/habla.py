"""Respuesta en audio para quien habló por nota de voz (Amazon Polly).

Solo se usa en `POST /v2/chat/voz`: si la persona escribió, se le responde
en texto. El audio acompaña al texto, no lo reemplaza: las cifras completas
siguen en pantalla.

Lo delicado es QUÉ se lee y CÓMO se dicen los números, y eso se decide aquí,
en código (regla 1), no en el modelo ni en Polly:
- No se lee el resumen de la compra en viñetas ("asterisco asterisco
  Lotería dos puntos…"): solo la frase de cierre del agente.
- Los números de lotería (3 o 4 cifras sueltas) se dicen de a dos, como
  los dice la gente: 1525 → "quince, veinticinco"; 345 → "tres, cuarenta y
  cinco"; 0756 → "cero siete, cincuenta y seis". Nunca "mil quinientos
  veinticinco".
- Los valores en pesos van en palabras ("mil pesos"), las horas en palabras
  ("nueve y cincuenta de la noche") y las fechas sin año.
Se pasa a Polly texto plano ya convertido, sin SSML: así funciona igual con
cualquier voz o motor.
"""
import logging
import re
from functools import lru_cache

import boto3

from app.config import settings

logger = logging.getLogger(__name__)

# Polly admite 3.000 caracteres por petición; una respuesta hablada larga
# además cansa. Se corta en una frase completa.
MAX_CARACTERES = 450

_UNIDADES = (
    "cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho",
    "nueve", "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis",
    "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós",
    "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete",
    "veintiocho", "veintinueve",
)
_DECENAS = ("", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa")
_CENTENAS = (
    "", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos",
    "seiscientos", "setecientos", "ochocientos", "novecientos",
)
_MESES = (
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
    "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


def _menor_de_mil(n: int) -> str:
    if n < 30:
        return _UNIDADES[n]
    if n < 100:
        d, u = divmod(n, 10)
        return _DECENAS[d] + (f" y {_UNIDADES[u]}" if u else "")
    if n == 100:
        return "cien"
    c, resto = divmod(n, 100)
    return _CENTENAS[c] + (f" {_menor_de_mil(resto)}" if resto else "")


def en_palabras(n: int) -> str:
    """Entero en palabras, en español ("2576489364" → "dos mil quinientos…")."""
    if n < 1000:
        return _menor_de_mil(n)
    if n < 1_000_000:
        miles, resto = divmod(n, 1000)
        cabeza = "mil" if miles == 1 else f"{_menor_de_mil(miles)} mil"
        return cabeza + (f" {_menor_de_mil(resto)}" if resto else "")
    if n < 1_000_000_000_000:
        millones, resto = divmod(n, 1_000_000)
        cabeza = "un millón" if millones == 1 else f"{en_palabras(millones)} millones"
        return cabeza + (f" {en_palabras(resto)}" if resto else "")
    return " ".join(_UNIDADES[int(d)] for d in str(n))


def _apocopar(palabras: str) -> str:
    # "veintiuno mil" → "veintiún mil", "uno millones" no ocurre; "un peso".
    palabras = re.sub(r"\bveintiuno\b(?= (mil|millones|pesos))", "veintiún", palabras)
    return re.sub(r"\buno\b(?= (mil|millones|pesos))", "un", palabras)


def _pesos(m: re.Match) -> str:
    n = int(m.group(1).replace(".", ""))
    palabras = en_palabras(n)
    # "un millón de pesos", "dos mil millones de pesos"; "dos mil pesos".
    union = " de pesos" if re.search(r"(millón|millones)$", palabras) else " pesos"
    return _apocopar(palabras + union)


def _hora(m: re.Match) -> str:
    h, mm, sufijo = int(m.group(1)), int(m.group(2)), m.group(3).lower().replace(".", "").replace(" ", "")
    if sufijo == "am":
        franja = "de la mañana"
    elif h == 12:
        franja = "del mediodía"
    elif h < 7:
        franja = "de la tarde"
    else:
        franja = "de la noche"
    h12 = h if 1 <= h <= 12 else (h % 12 or 12)
    hora = "una" if h12 == 1 else en_palabras(h12)
    minutos = "" if mm == 0 else f" y {en_palabras(mm)}"
    return f"{hora}{minutos} {franja}"


def _fecha(m: re.Match) -> str:
    dia, mes = int(m.group(1)), int(m.group(2))
    if not 1 <= mes <= 12:
        return m.group(0)
    return f"{'primero' if dia == 1 else en_palabras(dia)} de {_MESES[mes]}"


def _par(cifras: str) -> str:
    # "07" → "cero siete", "00" → "cero cero": el cero de adelante se dice.
    if len(cifras) == 2 and cifras[0] == "0":
        return f"cero {_UNIDADES[int(cifras[1])]}"
    return en_palabras(int(cifras))


def _de_a_dos(m: re.Match) -> str:
    """1525 → "quince, veinticinco"; 345 → "tres, cuarenta y cinco" (la
    cifra suelta va adelante, como se dice: "el tres cuarenta y cinco")."""
    n = m.group(0)
    partes = [n[:2], n[2:]] if len(n) == 4 else [n[0], n[1:]]
    return ", ".join(_par(p) for p in partes)


def _cardinal(m: re.Match) -> str:
    return en_palabras(int(m.group(0)))


# Líneas que no se leen: el resumen de la compra, que ya está en pantalla.
# Solo las viñetas DE LA COMPRA (con "$" o con etiqueta "**Fecha:**"), los
# títulos sueltos ("**Chance**") y los totales. Pasó: se descartaban todas
# las viñetas y en "resultados de Chontico ayer" solo se leyó "Resultado del
# domingo…", sin los números (venían como "- **CHONTICO DIA**: 9466").
_VINETA = re.compile(r"^\s*[•\-*]\s")
_DE_LA_COMPRA = re.compile(r"\$|\*\*[^*]+:\*\*")
_TITULO_O_TOTAL = re.compile(
    r"^\s*(\*\*[^*]+\*\*:?\s*$|\*\*(Total|Tus compras)\b)", re.IGNORECASE
)


_SIGLAS = {"PQRS", "IVA", "ONJ", "SMS", "PSE", "NIT"}


def _se_lee(linea: str) -> bool:
    if not linea.strip() or _TITULO_O_TOTAL.match(linea):
        return False
    return not (_VINETA.match(linea) and _DE_LA_COMPRA.search(linea))


def texto_hablado(texto: str) -> str:
    """La parte de la respuesta que se lee en voz alta, con los números ya
    en palabras. Vacío si no queda nada que leer."""
    lineas = [_VINETA.sub("", l).strip() for l in texto.splitlines() if _se_lee(l)]
    # Cada línea como frase: "CHONTICO DIA: …" no se pega a la siguiente.
    t = " ".join(l if l[-1:] in ".?!:" else l + "." for l in lineas if l)
    t = re.sub(r"[*_`#>]", "", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", t)  # emojis
    t = re.sub(r"https?://\S+", "", t)
    # "CHONTICO DIA" en mayúsculas se puede leer deletreado: "Chontico Dia".
    # Las siglas sí se dejan.
    t = re.sub(
        r"\b[A-ZÁÉÍÓÚÑ]{3,}\b",
        lambda m: m.group(0) if m.group(0) in _SIGLAS else m.group(0).capitalize(),
        t,
    )

    t = re.sub(r"\$\s?(\d{1,3}(?:\.\d{3})+|\d+)", _pesos, t)
    # El punto de "p.m." solo se come si la frase sigue en minúscula: en
    # "9:50 PM. El acumulado" ese punto cierra la frase.
    t = re.sub(r"\b(\d{1,2}):(\d{2})\s*((?:a|p)\.?\s?m\b(?:\.(?=\s+(?-i:[a-záéíóúñ])))?)", _hora, t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d{1,2})/(\d{1,2})/\d{4}\b", _fecha, t)
    t = re.sub(r"\b(\d{1,3})\s?%", lambda m: f"{en_palabras(int(m.group(1)))} por ciento", t)
    # La serie del billete es un número, no se dice de a dos: "serie 332" →
    # "serie trescientos treinta y dos".
    t = re.sub(r"(?i)\b(serie\s+)(\d{1,4})\b", lambda m: m.group(1) + en_palabras(int(m.group(2))), t)
    # Números de lotería: 3 o 4 cifras sueltas, de a dos.
    # (Sin dígito pegado ni "1.5"/"1,5": "5418," al final de frase sí cuenta.)
    t = re.sub(r"(?<!\d)(?<!\d[.,])\d{3,4}(?!\d)(?![.,]\d)", _de_a_dos, t)
    # El resto ("2 compras", "15 días", "el 58") como cardinales.
    t = re.sub(r"(?<!\d)(?<!\d[.,])\d{1,2}(?!\d)(?![.,]\d)", _cardinal, t)
    t = _apocopar(t)
    t = re.sub(r"\s+", " ", t).strip()

    if len(t) > MAX_CARACTERES:
        corte = max(t.rfind(". ", 0, MAX_CARACTERES), t.rfind("? ", 0, MAX_CARACTERES))
        t = (t[: corte + 1] if corte > 0 else t[:MAX_CARACTERES]) + " El resto lo ves en pantalla."
    return t


@lru_cache(maxsize=1)
def _polly():
    return boto3.client("polly", region_name=settings.aws_region)


# Formato de salida → parámetros de Polly. "ogg" (Ogg/Opus) es el de las
# notas de voz de WhatsApp: se envía tal cual, sin convertir. Polly solo
# acepta 48 kHz en Ogg/Opus (con 16 kHz da InvalidSampleRateException).
_SALIDA = {
    "mp3": {"OutputFormat": "mp3", "SampleRate": "24000"},
    "ogg": {"OutputFormat": "ogg_opus", "SampleRate": "48000"},
}


def sintetizar(texto: str, formato: str = "mp3") -> bytes:
    """Audio de `texto` (MP3 u Ogg/Opus) con la voz y el motor configurados."""
    r = _polly().synthesize_speech(
        Text=texto,
        TextType="text",
        VoiceId=settings.agente_voz_respuesta_voz,
        Engine=settings.agente_voz_respuesta_motor,
        **_SALIDA[formato],
    )
    return r["AudioStream"].read()


def audio_de(texto_respuesta: str, formato: str = "mp3") -> tuple[bytes, str] | None:
    """(audio, texto leído) o None si no hay qué leer o Polly falló. Nunca
    lanza: si el audio falla, la persona igual tiene la respuesta escrita."""
    hablado = texto_hablado(texto_respuesta)
    if not hablado:
        return None
    try:
        return sintetizar(hablado, formato), hablado
    except Exception:
        logger.exception("No se pudo generar el audio de la respuesta")
        return None
