"""`calcular_premio_chance`: cuánto se gana con un chance, calculado en código.

Para que el agente pueda asesorar ("con un chance de $1.000 en directo, si
acierta, gana $X") sin hacer la cuenta él (regla 1 del proyecto).

Fuentes:
- Directo 3 y Directo 4: el multiplicador VIVO de `/chance/premio-config` del
  backend de ventas, el mismo que usa el simulador de la pantalla ("Con esta
  apuesta podrías ganar"): base del Decreto 1350 de 2003 + el "encima" que
  configura el portal administrativo (hoy 400 × 1,8 = 720 y 4.500 × 1,2 =
  5.400).
- Combinado 3/4, Pata y Uña: la tabla de `knowledge/chance-tradicional.md`
  (Decreto 1350, art. 3). El backend no les aplica encima.
- IVA: el valor que paga la persona incluye IVA; el premio se calcula sobre
  la apuesta sin IVA (valor ÷ `factorIva`, que viene del mismo endpoint).
- Retención: el porcentaje y el umbral también vienen del endpoint (hoy 20%
  sobre premios mayores a $2.513.952, igual que `premios.md`).

✅ Confirmado contra el simulador de la pantalla (25 nov 2026): $1.000 en
Directo 4 cifras → "podrías ganar $3.630.252", igual que aquí (valor ÷ 1,19 ×
5.400, menos el 20% de retención); $6.600 en Directo 3 → $3.194.622; y $1.000
en Combinado 4 → $174.790, en Pata → $42.017 y en Uña → $4.202 (÷ 1,19 × lo
que paga por peso, sin encima). Combinado 3 sigue la misma regla y es la
única que no se ha visto en la pantalla.
"""
import logging
import math
import time
from typing import NamedTuple

import httpx

from app.config import settings
from app.flujos.motor import formatear_pesos

logger = logging.getLogger(__name__)

MINIMO_COLILLA = 600
_CACHE_SEGUNDOS = 600
_cache: tuple[float, dict] | None = None

# Probabilidad de acertar con UN número: cada cifra tiene 10 opciones y todos
# los números son igual de probables (`chance-tradicional.md`). Es aritmética,
# no un dato del negocio.
_PROBABILIDAD = {"directo4": 10_000, "directo3": 1_000, "pata": 100, "una": 10}


class Modalidad(NamedTuple):
    clave: str
    nombre: str
    cifras: int
    multiplicador: float


def _config() -> dict:
    global _cache
    if _cache and time.monotonic() - _cache[0] < _CACHE_SEGUNDOS:
        return _cache[1]
    respuesta = httpx.get(f"{settings.backend_base_url}/chance/premio-config", timeout=10)
    respuesta.raise_for_status()
    datos = respuesta.json()
    _cache = (time.monotonic(), datos)
    return datos


def _modalidades(config: dict) -> list[Modalidad]:
    return [
        Modalidad("directo4", "Directo 4 cifras", 4, float(config["cuatroCifras"]["multiplicador"])),
        Modalidad("combinado4", "Combinado 4 cifras", 4, 208),
        Modalidad("directo3", "Directo 3 cifras", 3, float(config["tresCifras"]["multiplicador"])),
        Modalidad("combinado3", "Combinado 3 cifras", 3, 83),
        Modalidad("pata", "Pata (2 cifras)", 2, 50),
        Modalidad("una", "Uña (1 cifra)", 1, 5),
    ]


def _premio(valor: int, m: Modalidad, config: dict) -> tuple[int, int]:
    """(premio bruto, premio neto después de retención)."""
    # Redondeo al peso más cercano, como el simulador: $1.000 en Combinado 4
    # da 174.789,92 y la pantalla muestra $174.790 (truncando salía $174.789).
    bruto = round(valor / float(config["factorIva"]) * m.multiplicador)
    umbral = float(config["retencion"]["umbral"])
    porcentaje = float(config["retencion"]["porcentaje"]) / 100
    neto = round(bruto * (1 - porcentaje)) if bruto > umbral else bruto
    return bruto, neto


def _valor_para(objetivo_neto: int, m: Modalidad, config: dict) -> int:
    """El menor valor, en múltiplos de $100 y desde el mínimo de la colilla,
    cuyo premio NETO llega al objetivo."""
    valor = max(MINIMO_COLILLA, math.ceil(objetivo_neto * float(config["factorIva"]) / m.multiplicador / 100) * 100)
    while _premio(valor, m, config)[1] < objetivo_neto:
        valor += 100
    return valor


def _probabilidad(clave: str) -> str:
    if clave in _PROBABILIDAD:
        return f"1 en {_PROBABILIDAD[clave]:,}".replace(",", ".")
    return "mayor que la del directo; depende de si el número repite cifras"


def _linea(valor: int, m: Modalidad, config: dict) -> str:
    bruto, neto = _premio(valor, m, config)
    retencion = f" (bruto {formatear_pesos(bruto)}, menos retención)" if neto != bruto else ""
    return (
        f"- {m.nombre}: apostando {formatear_pesos(valor)} gana {formatear_pesos(neto)}"
        f"{retencion}. Probabilidad de acertar: {_probabilidad(m.clave)}."
    )


def _con_presupuesto(valor: int, objetivo: int, modalidades: list[Modalidad], config: dict) -> str:
    """Tiene un presupuesto Y un objetivo. Se recomienda, entre las que llegan
    al objetivo con ese valor, la MÁS PROBABLE; y se dice cuánto le basta en
    esa modalidad, que puede ser menos de lo que pensaba apostar. Nunca se
    sugiere apostar más: si ninguna llega, se dice tal cual."""
    if valor < MINIMO_COLILLA:
        return f"El mínimo por colilla es {formatear_pesos(MINIMO_COLILLA)}."
    lineas, cumplen = [], []
    for m in modalidades:
        neto = _premio(valor, m, config)[1]
        marca = "SÍ llega al objetivo" if neto >= objetivo else "no llega"
        lineas.append(_linea(valor, m, config) + f" → {marca}.")
        if neto >= objetivo:
            cumplen.append(m)
    texto = (
        f"Con {formatear_pesos(valor)}, para recibir al menos "
        f"{formatear_pesos(objetivo)}:\n" + "\n".join(lineas)
    )
    if not cumplen:
        return texto + (
            "\nNINGUNA llega al objetivo con ese valor. Díselo tal cual y ofrece "
            "la que más se acerque. NO le sugieras apostar más."
        )
    mejor = max(cumplen, key=lambda m: -_PROBABILIDAD.get(m.clave, 1_000_000))
    basta = _valor_para(objetivo, mejor, config)
    extra = (
        f" Para ese objetivo le basta con {formatear_pesos(basta)} en esa "
        f"modalidad (gana {formatear_pesos(_premio(basta, mejor, config)[1])})."
        if basta < valor else ""
    )
    return texto + (
        f"\nRECOMENDACIÓN (la más probable que llega al objetivo con su "
        f"presupuesto): {mejor.nombre} con {formatear_pesos(valor)}.{extra} NO le "
        f"sugieras apostar más."
    )


CALCULAR_PREMIO_CHANCE = {
    "name": "calcular_premio_chance",
    "description": (
        "Calcula en código cuánto se gana con un chance tradicional, con los "
        "parámetros reales del simulador de la pantalla (encima, IVA y "
        "retención). Úsala SIEMPRE que la persona quiera saber cuánto gana con "
        "cierto valor (`valor`), o cuánto tiene que apostar para ganar cierto "
        "premio (`objetivo`, en pesos que recibe). Si dijo las dos cosas, manda "
        "las dos. Si dijo cuánto quiere ganar, llámala de una vez con "
        "`objetivo`: no le preguntes primero cuánto quiere apostar. Nunca hagas "
        "esa cuenta tú ni des una cifra que no venga de aquí. Devuelve cada "
        "modalidad con su valor, su premio, su probabilidad y una RECOMENDACIÓN "
        "ya calculada: úsala."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "valor": {"type": "integer", "description": "Pesos que apuesta (IVA incluido)."},
            "objetivo": {"type": "integer", "description": "Premio que quiere recibir, en pesos."},
        },
    },
}
NOMBRE_CALCULAR_PREMIO_CHANCE = CALCULAR_PREMIO_CHANCE["name"]


def calcular(valor: int | None = None, objetivo: int | None = None) -> str:
    try:
        config = _config()
        modalidades = _modalidades(config)
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        logger.exception("No se pudo consultar /chance/premio-config")
        return (
            "No se pudo consultar la calculadora de premios en este momento. Da "
            "solo lo que dice el material (cuánto paga cada modalidad por peso) "
            "y no calcules montos."
        )

    umbral = formatear_pesos(int(float(config["retencion"]["umbral"])))
    pie = (
        f"\nNotas: el premio se calcula sobre la apuesta sin IVA. Por encima de "
        f"{umbral} se retiene el {config['retencion']['porcentaje']}% (ya "
        f"descontado arriba). Todos los números tienen la misma probabilidad: "
        f"más premio = menos probable. Valores calculados por el sistema: "
        f"cópialos tal cual."
    )
    if objetivo and valor:
        return _con_presupuesto(int(valor), int(objetivo), modalidades, config) + pie
    if objetivo:
        # Ordenadas de menor a mayor valor: la recomendación (la primera) la
        # elige el código. Pasó que el modelo improvisó una cifra ("con $6.600
        # un Directo 3 le daría cerca de 400 mil": en realidad, $3.194.622).
        opciones = sorted(
            ((_valor_para(int(objetivo), m, config), m) for m in modalidades),
            key=lambda par: (par[0], -_PROBABILIDAD.get(par[1].clave, 0)),
        )
        lineas = [_linea(v, m, config) for v, m in opciones]
        v, m = opciones[0]
        return (
            f"Para recibir al menos {formatear_pesos(int(objetivo))}:\n"
            + "\n".join(lineas)
            + f"\nRECOMENDACIÓN (menor valor que lo cumple): {m.nombre} con "
            f"{formatear_pesos(v)}. Ofrece también una más probable de la lista."
            + pie
        )
    if valor:
        if valor < MINIMO_COLILLA:
            return f"El mínimo por colilla es {formatear_pesos(MINIMO_COLILLA)}."
        lineas = [_linea(int(valor), m, config) for m in modalidades]
        return f"Con un chance de {formatear_pesos(int(valor))}:\n" + "\n".join(lineas) + pie
    return "Indica `valor` (lo que apuesta) u `objetivo` (lo que quiere ganar)."
