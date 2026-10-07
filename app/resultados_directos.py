"""Resultados de loterías respondidos en código, sin el modelo.

Un número ganador mal dicho le puede hacer creer a alguien que ganó (o que
perdió). El 06/10/2026 el modelo inventó seis seguidos para Boyacá (bug #21
en RESUMEN_SESION.md). Verificar su salida ayuda, pero no basta: aun con el
número real, el modelo puede ponerle la lotería o la fecha equivocada. Así
que, cuando el código entiende la pregunta, el modelo no participa:

1. La LOTERÍA se reconoce por palabra clave (`_LOTERIAS`) en el mensaje — o,
   en un seguimiento ("y el sábado?"), en la última respuesta de resultado.
2. La FECHA se interpreta con el mismo parser de la herramienta.
3. Se consulta la fuente y se redacta con `resultados.texto_para_usuario`.

Ante la duda (lotería que no está en la tabla, fecha ambigua como "el otro
sábado"), devuelve None y la pregunta sigue al modelo — que igual tampoco
redacta el número: ver `bedrock.stream_chat`. Mismo criterio que `router.py`.
"""
import re
import unicodedata
from datetime import datetime

from app.tools.resultados import BOGOTA, _parsear_fecha, buscar, texto_para_usuario

# Palabra clave que escribe la gente -> cómo se le pide a la fuente. La
# búsqueda (`resultados._coincide`) exige que todas las palabras de la
# consulta estén en el nombre, así que "chontico" trae Día y Noche, y
# "chontico noche" solo la de la noche.
#
# Si la fuente agrega una lotería nueva que no está aquí, no se rompe nada:
# esa pregunta sigue yendo al modelo. Se agrega aquí para que sea directa.
_LOTERIAS: dict[str, str] = {
    "antioquenita": "antioquenita",
    "astro": "astro",
    "cafetero": "cafetero",
    "chontico": "chontico",
    "culona": "culona",
    "dorado": "dorado",
    "fantastica": "fantastica",
    "caribena": "caribena",
    "paisita": "paisita",
    "paisa": "paisa",
    "pick": "pick",
    "pijao": "pijao",
    "saman": "saman",
    "sinuano": "sinuano",
    "cruz roja": "cruz roja",
    "super chontico": "super chontico",
    "extra": "extra",
    "bogota": "bogota",
    "boyaca": "boyaca",
    "cauca": "cauca",
    "cundinamarca": "cundinamarca",
    "huila": "huila",
    "manizales": "manizales",
    "medellin": "medellin",
    "meta": "meta",
    "quindio": "quindio",
    "risaralda": "risaralda",
    "santander": "santander",
    "tolima": "tolima",
    "valle": "valle",
}

# Lo que puede ir pegado al nombre para elegir UN sorteo de esa lotería:
# "chontico noche", "astro sol", "pick 3", "dorado tarde". Solo cuenta si va
# justo después del nombre: en "chontico del día 3 de octubre" el "día" y el
# "3" son de la fecha, no del sorteo.
_VARIANTES = {"dia", "noche", "tarde", "manana", "sol", "luna", "3", "4"}

# Palabras que dicen "quiero un resultado".
_PIDE_RESULTADO = re.compile(
    r"\b(cayo|cayeron|salio|salieron|resultado|resultados|ganador|ganadores|gano|jugo)\b"
)

# Lo que hace que una fecha sea ambigua: mejor que pregunte el modelo.
_AMBIGUO = re.compile(r"\b(otro|otra|antepasado|antepasada)\b")

# Si queda algo de esto después de quitar la lotería, el usuario dijo una
# fecha (y hay que interpretarla); si no, quiere el más reciente.
_HABLA_DE_FECHA = re.compile(
    r"\d|\b(hoy|ayer|anteayer|antier|hace|semana|lunes|martes|miercoles|jueves|"
    r"viernes|sabado|domingo|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\b"
)

_FECHA_NUMERICA = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?\b")

MAX_PALABRAS_SEGUIMIENTO = 8

# Marca con la que empieza toda respuesta de resultado redactada en código
# (ver `texto_para_usuario`): así se reconoce en el historial que lo anterior
# fue un resultado, y de qué lotería.
_ES_RESULTADO = re.compile(r"^(Resultado|Resultados) del \*\*|no hubo sorteo de|^El más reciente", re.M)


def _normalizar(texto: str) -> str:
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    plano = "".join(c for c in plano if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9\s]", " ", plano)


def loterias_en(texto: str) -> tuple[list[str], str]:
    """(consultas para la fuente, texto sin los nombres de lotería).

    El texto sin las loterías es lo que se usa para buscar la fecha: así el
    "3" de "pick 3" no se toma como "el día 3".
    """
    palabras = _normalizar(texto).split()
    consultas: list[str] = []
    resto: list[str] = []
    i = 0
    while i < len(palabras):
        dos = " ".join(palabras[i:i + 2])
        if dos in _LOTERIAS:
            clave, largo = dos, 2
        elif palabras[i] in _LOTERIAS:
            clave, largo = palabras[i], 1
        else:
            resto.append(palabras[i])
            i += 1
            continue
        consulta = _LOTERIAS[clave]
        siguiente = palabras[i + largo] if i + largo < len(palabras) else None
        if siguiente in _VARIANTES:
            consulta = f"{consulta} {siguiente}"
            largo += 1
        if consulta not in consultas:
            consultas.append(consulta)
        i += largo
    return consultas, " ".join(resto)


def _loterias_de_respuesta(texto: str) -> list[str]:
    """Las loterías de una respuesta de resultado ya dada, para un seguimiento.

    Se leen de los nombres en negrilla que pone `texto_para_usuario`
    ("**LOTERIA BOYACA**: ...").
    """
    nombres = re.findall(r"\*\*([^*]+)\*\*:", texto)
    consultas: list[str] = []
    for nombre in nombres:
        for c in loterias_en(nombre)[0]:
            if c not in consultas:
                consultas.append(c)
    return consultas


def responder(pregunta: str, recientes_del_asistente: list[str]) -> str | None:
    """El resultado pedido, redactado en código. None si no es claro.

    `recientes_del_asistente`: las últimas respuestas del asistente, de la
    más vieja a la más nueva.
    """
    plano = _normalizar(pregunta)
    if _AMBIGUO.search(plano):
        return None

    consultas, resto = loterias_en(pregunta)
    pide = bool(_PIDE_RESULTADO.search(plano))

    # Seguimiento de un resultado ya dado: "y el sábado?", "de octubre el 3",
    # "y medellín?". Solo si es corto y lo último que se dio fue un resultado.
    anterior = recientes_del_asistente[-1] if recientes_del_asistente else ""
    seguimiento = (
        not pide
        and len(pregunta.split()) <= MAX_PALABRAS_SEGUIMIENTO
        and bool(_ES_RESULTADO.search(anterior))
    )
    if not pide and not seguimiento:
        return None

    habla_de_fecha = bool(_HABLA_DE_FECHA.search(resto))
    if not consultas and seguimiento:
        if not habla_de_fecha:
            return None  # "y eso cómo se cobra?" — no es otro resultado
        consultas = _loterias_de_respuesta(anterior)

    hoy = datetime.now(BOGOTA)
    fecha = None
    if habla_de_fecha:
        # Una fecha con barras o guiones ("20-10", "15/08/2026") se lee del
        # texto original: al normalizar, los signos se vuelven espacios.
        numerica = _FECHA_NUMERICA.search(pregunta)
        fecha = _parsear_fecha(numerica.group(0) if numerica else resto, hoy)
        if fecha is None:
            return None  # no se entendió la fecha: que pregunte el modelo

    if not consultas:
        # Pidió resultados sin decir de qué lotería: solo si dijo la fecha
        # ("qué cayó ayer"). "¿Cómo sé si gané?" no es una consulta de esto.
        if fecha is None:
            return None
        return texto_para_usuario(buscar(None, fecha))

    return "\n\n".join(texto_para_usuario(buscar(c, fecha)) for c in consultas)
