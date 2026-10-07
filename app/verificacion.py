"""Reconocer cuándo una respuesta del modelo está dando un resultado de sorteo.

El modelo NO redacta resultados (bug #21 en RESUMEN_SESION.md: inventó seis
números seguidos para Boyacá aunque el system prompt se lo prohibía). La
mayoría de las preguntas de resultados ni siquiera le llegan: las responde
`app/resultados_directos.py`. Para las que sí le llegan, `bedrock.stream_chat`
usa estas funciones para saber si lo que escribió es un resultado y, en ese
caso, lo reemplaza por la redacción hecha en código con el dato de la fuente.
"""
import re
import unicodedata

# Palabras con las que se da un resultado.
_PALABRAS_RESULTADO = re.compile(
    r"\b(cayo|cayeron|salio|salieron|ganador|ganadores|resultado|resultados|serie|signo)\b"
)

# Fechas (03/10/2026, 3-10, 2026-10-03): sus cifras no son números de sorteo.
_FECHAS = re.compile(r"\b\d{1,4}[/-]\d{1,2}(?:[/-]\d{1,4})?\b")

# Números de 3 o 4 cifras sueltos — el tamaño de un número de lotería o
# chance. Se excluyen los que forman parte de un monto ("$3.000", "4.500")
# para no confundir un precio con un resultado.
_NUMEROS = re.compile(r"(?<![\d$.,])\d{3,4}(?![\d]|[.,]\d)")

# Para decidir si conviene NO transmitir en vivo (ver `es_consulta_de_resultados`).
_PIDE_RESULTADO = re.compile(
    r"\b(cayo|cayeron|salio|salieron|resultado|resultados|ganador|gano|gane|jugo)\b"
)
# Un seguimiento corto ("y el sábado?", "de octubre el 3") no nombra el
# resultado, pero continúa la conversación sobre uno.
MAX_PALABRAS_SEGUIMIENTO = 8


def _plano(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in sin_tildes if unicodedata.category(c) != "Mn")


def parece_resultado(texto: str) -> bool:
    """Si el texto habla de un resultado de sorteo."""
    return bool(_PALABRAS_RESULTADO.search(_plano(texto)))


def da_un_resultado(texto: str) -> bool:
    """Si el texto DA un número de sorteo, no solo si habla del tema:
    "cómo se paga el número ganador" no es dar un resultado; "cayó el 7394"
    sí. Los montos ("$4.500") y las fechas no cuentan como números."""
    return parece_resultado(texto) and bool(_NUMEROS.search(_FECHAS.sub(" ", texto)))


def es_consulta_de_resultados(pregunta: str, recientes_del_asistente: list[str]) -> bool:
    """Si este turno probablemente termina dando un resultado.

    Sirve para decidir si se transmite la respuesta en vivo: si se transmite
    y después hay que reemplazarla, el usuario alcanza a ver el texto del
    modelo antes de que se borre — y en un tema de premios eso es justamente
    lo que no puede pasar. Un falso positivo solo cuesta que esa respuesta
    llegue entera en vez de letra por letra.

    `recientes_del_asistente` son las últimas respuestas del asistente, no
    solo la última: en medio puede haber una aclaración ("¿qué sábado?") y
    lo que el usuario contesta sigue siendo sobre el resultado.
    """
    if _PIDE_RESULTADO.search(_plano(pregunta)):
        return True
    return len(pregunta.split()) <= MAX_PALABRAS_SEGUIMIENTO and any(
        da_un_resultado(r) for r in recientes_del_asistente
    )
