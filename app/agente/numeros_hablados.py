"""Números dichos en palabras → cifras, para la transcripción de voz.

Por voz la gente dice el número de lotería de a dos ("el doce treinta y
ocho" = 1238, "el tres cuarenta y cinco" = 345, "cero siete cincuenta y
seis" = 0756) y Amazon Transcribe a veces lo entrega en palabras. Sin
convertirlo, "yo tengo el doce treinta y ocho, ¿gané?" no se comparaba
(producción, 30 nov 2026).

Solo se convierte lo que va justo después de "el", "al", "tengo",
"número", "jugué"…: "un chance" o "dos astros" no son números jugados, y
los valores en pesos ("de dos mil pesos") se dejan como están.
"""
import re
import unicodedata

_VALOR = {
    "cero": 0, "uno": 1, "un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4,
    "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19,
    "veinte": 20, "veintiuno": 21, "veintiun": 21, "veintidos": 22,
    "veintitres": 23, "veinticuatro": 24, "veinticinco": 25, "veintiseis": 26,
    "veintisiete": 27, "veintiocho": 28, "veintinueve": 29,
}
_DECENAS = {
    "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60,
    "setenta": 70, "ochenta": 80, "noventa": 90,
}
_CENTENAS = {
    "cien": 100, "ciento": 100, "doscientos": 200, "trescientos": 300,
    "cuatrocientos": 400, "quinientos": 500, "seiscientos": 600,
    "setecientos": 700, "ochocientos": 800, "novecientos": 900,
}
_NUMERICAS = set(_VALOR) | set(_DECENAS) | set(_CENTENAS) | {"mil", "y"}

_DISPARADOR = re.compile(
    r"\b(el|al|tengo|tenia|numero|jugue|juego|jugaba|compre|con el|del)\s+$"
)
_DESPUES_PLATA = re.compile(r"^\s*(pesos|mil|lucas|millones)\b")


def _plano(palabra: str) -> str:
    palabra = unicodedata.normalize("NFD", palabra.lower())
    return "".join(c for c in palabra if unicodedata.category(c) != "Mn")


def _grupos(palabras: list[str]) -> list[int] | None:
    """Los números de una racha ("doce treinta y ocho" → [12, 38]).
    None si la racha no se puede leer como números."""
    grupos: list[int] = []
    i = 0
    while i < len(palabras):
        p = palabras[i]
        actual = 0
        if p == "mil":
            # "mil doscientos treinta y ocho" = 1238 (un solo número).
            actual = 1000
            i += 1
            if i < len(palabras) and palabras[i] in _CENTENAS:
                actual += _CENTENAS[palabras[i]]
                i += 1
        elif p in _CENTENAS:
            actual = _CENTENAS[p]
            i += 1
        if i < len(palabras) and palabras[i] in _DECENAS and (actual == 0 or actual >= 100):
            actual += _DECENAS[palabras[i]]
            i += 1
            if i + 1 < len(palabras) and palabras[i] == "y" and palabras[i + 1] in _VALOR \
                    and _VALOR[palabras[i + 1]] < 10:
                actual += _VALOR[palabras[i + 1]]
                i += 2
        elif i < len(palabras) and palabras[i] in _VALOR and (actual == 0 or actual >= 100):
            if actual and _VALOR[palabras[i]] == 0:
                return None
            actual += _VALOR[palabras[i]]
            i += 1
        elif actual == 0:
            return None  # "y" suelta u otra cosa
        grupos.append(actual)
    return grupos


def _cifras(grupos: list[int]) -> str | None:
    if len(grupos) == 1:
        texto = str(grupos[0])
    else:
        # De a dos: cada grupo con sus cifras ("cero", "siete" → "07").
        texto = "".join(str(g) for g in grupos)
    return texto if 2 <= len(texto) <= 4 else None


# Transcribe también entrega el número dicho de a dos como una hora: "al doce
# treinta y ocho" → "al 12:38" (nota Ogg/Opus de prueba, 17 dic 2026). Tras
# un disparador y sin nada de hora después (a. m., p. m., horas) es un
# número jugado: "al 1238".
_COMO_HORA = re.compile(
    r"\b(el|al|tengo|ten[ií]a|n[uú]mero|jugu[eé]|juego|jugaba|compr[eé]|con el|del)"
    r"\s+(\d{1,2}):(\d{2})\b"
    r"(?!\s*(?:a\.?\s?m\b|p\.?\s?m\b|am\b|pm\b|horas?\b|de la\b|del d[ií]a\b))",
    re.I,
)


def convertir(texto: str) -> str:
    """El texto con los números jugados dichos en palabras pasados a cifras."""
    texto = _COMO_HORA.sub(lambda m: f"{m.group(1)} {m.group(2)}{m.group(3)}", texto)
    tokens = [t for t in re.split(r"(\s+|[,.;:¿?¡!])", texto) if t]
    salida: list[str] = []
    i = 0
    while i < len(tokens):
        # ¿Empieza aquí una racha de palabras numéricas tras un disparador?
        j, racha = i, []
        while j < len(tokens):
            t = tokens[j]
            if _plano(t) in _NUMERICAS:
                racha.append(_plano(t))
                j += 1
            elif t.isspace() or t == ",":
                j += 1
            else:
                break
        previo = _plano("".join(salida[-6:]))
        resto = "".join(tokens[j:])
        if racha and racha[-1] == "y":
            racha.pop()
        if racha and _DISPARADOR.search(previo) and not _DESPUES_PLATA.match(_plano(resto)):
            grupos = _grupos(racha)
            cifras = _cifras(grupos) if grupos else None
            if cifras:
                # Se conserva el espacio/puntuación final de la racha.
                k = j
                while k > i and (tokens[k - 1].isspace() or tokens[k - 1] == ","):
                    k -= 1
                salida.append(cifras)
                salida.extend(tokens[k:j])
                i = j
                continue
        salida.append(tokens[i])
        i += 1
    return "".join(salida)
