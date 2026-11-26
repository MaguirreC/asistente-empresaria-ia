"""Cuánto paga Astro, calculado en código (regla 1).

Pasó: "¿qué es el astro y cuánto me gano si le meto 2 mil?" y el modelo
multiplicó él mismo (42.000 × $2.000 = $84.000.000). La cuenta salió bien,
pero la regla es que el modelo no hace cuentas de dinero. Además, en chance
el premio se calcula sobre la apuesta sin IVA y lleva retención; en Astro eso
NO está confirmado (`_PENDIENTES.md`), así que aquí se da el valor bruto del
plan de premios de `astro.md` y se avisa, sin inventar un neto.
"""
from app.flujos import astro
from app.flujos.motor import formatear_pesos

# Plan de premios de `app/knowledge/astro.md` ("veces lo apostado").
# Si cambia allá, cambia aquí.
PLAN = (
    ("Las 4 cifras + signo", 42_000),
    ("Las últimas 3 cifras + signo", 1_000),
    ("Las últimas 2 cifras + signo", 100),
)

CALCULAR_PREMIO_ASTRO = {
    "name": "calcular_premio_astro",
    "description": (
        "Calcula en código cuánto paga Astro con cierto valor apostado, según "
        "el plan de premios. Úsala SIEMPRE que la persona pregunte cuánto gana "
        "en Astro con un valor: nunca hagas tú la multiplicación ni des una "
        "cifra que no venga de aquí."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "valor": {"type": "integer", "description": "Pesos que apuesta en Astro."},
        },
        "required": ["valor"],
    },
}
NOMBRE_CALCULAR_PREMIO_ASTRO = CALCULAR_PREMIO_ASTRO["name"]


def calcular(valor: int | None) -> str:
    try:
        valor = int(valor or 0)
    except (TypeError, ValueError):
        valor = 0
    minimo, maximo = astro.VALOR_MINIMO, astro.VALOR_MAXIMO
    if not minimo <= valor <= maximo:
        return (
            f"En Astro se apuesta entre {formatear_pesos(minimo)} y "
            f"{formatear_pesos(maximo)}. Dile ese rango y pregúntale cuánto quiere apostar."
        )
    lineas = [f"Con {formatear_pesos(valor)} en Astro, si acierta:"]
    lineas += [f"- {acierto}: {formatear_pesos(valor * veces)}" for acierto, veces in PLAN]
    lineas.append(
        "Notas: los premios son excluyentes (se paga solo el mayor). Son "
        "valores del plan de premios, ANTES de impuestos: dilo así (\"el plan "
        "de premios paga…\") y aclara que a los premios grandes se les aplica "
        "la retención de ley, sin calcularla. Con el signo \"Todos\" el premio "
        "no está confirmado: no lo prometas. Valores calculados por el "
        "sistema: cópialos tal cual."
    )
    return "\n".join(lineas)
