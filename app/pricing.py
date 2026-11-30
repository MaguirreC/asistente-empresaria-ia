"""Estimación de costo por consulta.

Es una ESTIMACIÓN calculada con las tarifas públicas de Bedrock y las reglas
de cacheo de Anthropic (escritura 1,25×, lectura 0,1× sobre el precio de
entrada, con TTL de 5 minutos — el que usamos). No sustituye la factura real
de AWS: para el gasto exacto, revisar Cost Explorer o la consola de Bedrock.

Verificado contra la página de precios de Bedrock (2026-07-29):
https://aws.amazon.com/bedrock/pricing/
"""
from dataclasses import dataclass

MULTIPLICADOR_ESCRITURA_CACHE = 1.25
MULTIPLICADOR_LECTURA_CACHE = 0.1


@dataclass(frozen=True)
class Tarifa:
    entrada_por_millon: float
    salida_por_millon: float
    # Si el modelo no lee el caché al 0,1× de la entrada (Sonnet 5.5: $0,10).
    lectura_cache_por_millon: float | None = None


# USD por millón de tokens. IDs tal como los usa Bedrock (prefijo "anthropic.").
TARIFAS: dict[str, Tarifa] = {
    "anthropic.claude-haiku-4-5": Tarifa(entrada_por_millon=1.00, salida_por_millon=5.00),
    # Precio promocional de lanzamiento vigente hasta 2026-08-31; después sube
    # a $3.00 / $15.00. Si el proyecto sigue activo tras esa fecha, actualizar.
    "anthropic.claude-sonnet-5": Tarifa(entrada_por_millon=2.00, salida_por_millon=10.00),
    # Tarifas de la API de Anthropic (no verificadas en la página de Bedrock);
    # para cuando la cuenta tenga habilitados estos modelos.
    "anthropic.claude-haiku-5-5": Tarifa(entrada_por_millon=0.10, salida_por_millon=0.50),
    "anthropic.claude-sonnet-5-5": Tarifa(
        entrada_por_millon=2.00, salida_por_millon=10.00, lectura_cache_por_millon=0.10
    ),
}

# Perfiles de inferencia (`us.anthropic.…`): mismo modelo, misma tarifa.
_PREFIJOS_PERFIL = ("us.", "global.", "eu.", "apac.")


def _sin_perfil(modelo: str) -> str:
    for prefijo in _PREFIJOS_PERFIL:
        if modelo.startswith(prefijo):
            return modelo[len(prefijo):]
    return modelo

# Si se usa un modelo sin tarifa registrada, se estima con la más cara conocida
# en vez de mostrar $0 — subestimar el gasto es el error que no queremos cometer.
_TARIFA_POR_DEFECTO = max(TARIFAS.values(), key=lambda t: t.entrada_por_millon)


def calcular_costo_usd(
    modelo: str,
    input_tokens: int,
    output_tokens: int,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
    multiplicador_escritura: float = MULTIPLICADOR_ESCRITURA_CACHE,
) -> float:
    """Costo estimado de una sola llamada al modelo, en dólares.

    `multiplicador_escritura`: 1,25× para el caché de 5 minutos y 2× para el
    de 1 hora. El agente (app/agente) pasa 2.0 porque cachea a 1 hora.
    """
    tarifa = TARIFAS.get(_sin_perfil(modelo), _TARIFA_POR_DEFECTO)

    costo_entrada = (input_tokens / 1_000_000) * tarifa.entrada_por_millon
    costo_escritura = (
        (cache_creation_input_tokens / 1_000_000)
        * tarifa.entrada_por_millon
        * multiplicador_escritura
    )
    lectura = (
        tarifa.lectura_cache_por_millon
        if tarifa.lectura_cache_por_millon is not None
        else tarifa.entrada_por_millon * MULTIPLICADOR_LECTURA_CACHE
    )
    costo_lectura = (cache_read_input_tokens / 1_000_000) * lectura
    costo_salida = (output_tokens / 1_000_000) * tarifa.salida_por_millon

    return costo_entrada + costo_escritura + costo_lectura + costo_salida
