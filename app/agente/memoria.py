"""Memoria de la conversación, guardada en el servidor.

En `/chat` el front manda el historial completo en cada turno. El agente no
puede depender de eso: WhatsApp manda un mensaje suelto, sin historial. Así
que la conversación vive aquí, con clave `id` (`web:<uuid>` o, más adelante,
`wa:<teléfono>`), y expira sola.

Solo se guarda el TEXTO de cada turno (usuario y asistente), no los bloques
internos de herramientas ni de razonamiento: es lo que necesita el siguiente
turno para tener contexto y lo que permite cambiar de modelo sin arrastrar
bloques que el otro modelo no sabe leer.

Con `AGENTE_TABLA_CONVERSACIONES` vacío se usa la memoria del proceso: sirve
en local, con una sola instancia. En ECS con varias tareas hace falta la tabla.
"""
import json
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings

logger = logging.getLogger(__name__)

# Respaldo local de las conversaciones (sin tabla de DynamoDB). Va en la
# raíz del proyecto y está en .gitignore.
ARCHIVO_LOCAL = Path(__file__).resolve().parents[2] / ".agente_conversaciones.json"

# Turnos que se le mandan al modelo. Una conversación de venta rara vez pasa
# de esto; más atrás solo encarece cada turno sin aportar contexto útil.
MAX_MENSAJES_AL_MODELO = 40


@dataclass
class Conversacion:
    id: str
    mensajes: list[dict] = field(default_factory=list)   # [{"role", "content"}]
    costo_usd: float = 0.0
    # Turnos que le quedan al modelo avanzado antes de volver al rápido.
    turnos_avanzado: int = 0
    # Datos ya confirmados de cada compra, por "producto:apuesta". Sirve para
    # que una corrección no vuelva a sortear lo que ya salió al azar.
    compras: dict = field(default_factory=dict)
    # Productos que ya se ofrecieron como venta cruzada: cada uno se ofrece
    # una sola vez por conversación (ver `app/agente/venta_cruzada.py`).
    ofertas: list = field(default_factory=list)
    # Compras ya listas en la conversación, por "producto:apuesta":
    # {"formulario": {...}, "resumen": "..."}. El cierre muestra todas, no
    # solo la del último mensaje (pasó: Astro + chance y el resumen final
    # solo traía el chance).
    carrito: dict = field(default_factory=dict)
    actualizada: float = field(default_factory=time.time)

    def para_el_modelo(self) -> list[dict]:
        recientes = self.mensajes[-MAX_MENSAJES_AL_MODELO:]
        # La API exige que la conversación empiece por el usuario.
        while recientes and recientes[0]["role"] != "user":
            recientes = recientes[1:]
        return recientes

    @property
    def turnos(self) -> int:
        return sum(1 for m in self.mensajes if m["role"] == "user")


def nuevo_id(canal: str = "web") -> str:
    return f"{canal}:{uuid.uuid4().hex}"


# --- Almacenes -------------------------------------------------------------
class _EnMemoria:
    """Para local. Se respalda en un archivo JSON para sobrevivir a los
    reinicios de `run_dev.py`, que recarga el proceso con cada archivo
    guardado: pasó que una conversación de Chance Millonario perdió todo su
    historial entre dos mensajes, y el agente respondió como si fuera una
    conversación nueva (ofreciendo otros productos)."""

    def __init__(self, archivo: Path | None = None) -> None:
        self._archivo = archivo
        self._lock = threading.Lock()
        self._datos: dict[str, dict] = {}
        if archivo and archivo.exists():
            try:
                self._datos = json.loads(archivo.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("No se pudo leer %s; se empieza vacío", archivo)

    def _persistir(self) -> None:
        if not self._archivo:
            return
        try:
            self._archivo.write_text(json.dumps(self._datos, ensure_ascii=False), encoding="utf-8")
        except OSError:
            logger.warning("No se pudo escribir %s", self._archivo)

    def cargar(self, id_: str) -> Conversacion | None:
        with self._lock:
            crudo = self._datos.get(id_)
        if crudo is None:
            return None
        if time.time() - crudo["actualizada"] > settings.agente_horas_retencion * 3600:
            return None
        return Conversacion(**json.loads(json.dumps(crudo)))

    def guardar(self, conv: Conversacion) -> None:
        conv.actualizada = time.time()
        with self._lock:
            self._datos[conv.id] = json.loads(json.dumps(asdict(conv)))
            # Se podan las vencidas para que el archivo no crezca sin fin.
            limite = time.time() - settings.agente_horas_retencion * 3600
            self._datos = {k: v for k, v in self._datos.items() if v["actualizada"] > limite}
            self._persistir()


class _DynamoDB:
    def __init__(self, tabla: str) -> None:
        recurso = boto3.resource(
            "dynamodb",
            region_name=settings.aws_region,
            config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2}),
        )
        self._tabla = recurso.Table(tabla)

    def cargar(self, id_: str) -> Conversacion | None:
        item = self._tabla.get_item(Key={"id": id_}).get("Item")
        if not item:
            return None
        return Conversacion(
            id=item["id"],
            mensajes=json.loads(item["mensajes"]),
            costo_usd=int(item.get("costo_micro_usd", 0)) / 1_000_000,
            turnos_avanzado=int(item.get("turnos_avanzado", 0)),
            compras=json.loads(item.get("compras", "{}")),
            ofertas=json.loads(item.get("ofertas", "[]")),
            carrito=json.loads(item.get("carrito", "{}")),
            actualizada=float(item.get("actualizada", 0)),
        )

    def guardar(self, conv: Conversacion) -> None:
        conv.actualizada = time.time()
        self._tabla.put_item(
            Item={
                "id": conv.id,
                # Como texto JSON: DynamoDB no acepta float y las listas
                # anidadas de mapas son incómodas de leer a mano.
                "mensajes": json.dumps(conv.mensajes, ensure_ascii=False),
                "costo_micro_usd": int(round(conv.costo_usd * 1_000_000)),
                "turnos_avanzado": conv.turnos_avanzado,
                "compras": json.dumps(conv.compras, ensure_ascii=False),
                "ofertas": json.dumps(conv.ofertas, ensure_ascii=False),
                "carrito": json.dumps(conv.carrito, ensure_ascii=False),
                "actualizada": Decimal(str(round(conv.actualizada, 3))),
                "ttl": int(conv.actualizada + settings.agente_horas_retencion * 3600),
            }
        )


@lru_cache(maxsize=1)
def _almacen():
    if settings.agente_tabla_conversaciones:
        logger.info("Conversaciones del agente en DynamoDB (%s)",
                    settings.agente_tabla_conversaciones)
        return _DynamoDB(settings.agente_tabla_conversaciones)
    logger.warning(
        "Conversaciones del agente en memoria local, respaldadas en %s (solo para local)",
        ARCHIVO_LOCAL,
    )
    return _EnMemoria(ARCHIVO_LOCAL)


def cargar_o_crear(id_: str | None, canal: str = "web") -> Conversacion:
    """La conversación con ese id, o una nueva si no existe o expiró.

    Si el almacén falla se arranca una conversación vacía: perder el contexto
    es malo, pero dejar al usuario sin respuesta es peor.
    """
    if id_:
        try:
            conv = _almacen().cargar(id_)
            if conv is not None:
                return conv
        except (BotoCoreError, ClientError, ValueError):
            logger.exception("No se pudo cargar la conversación %s", id_)
    return Conversacion(id=id_ or nuevo_id(canal))


def guardar(conv: Conversacion) -> None:
    """Nunca lanza: el usuario ya tiene su respuesta."""
    try:
        _almacen().guardar(conv)
    except (BotoCoreError, ClientError, ValueError):
        logger.exception("No se pudo guardar la conversación %s", conv.id)
