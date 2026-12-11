"""Llena la tabla del histórico de resultados (`app/tools/historico.py`).

Trae los números ganadores del último año, de todas las loterías, por el
proxy del backend de ventas (`/resultados/historico`), y reescribe la tabla de DynamoDB: un ítem por lotería (clave
`loteria` = código, `nombre`, `sorteos` como texto JSON con
[[fecha, número], ...] del más reciente al más antiguo) y un ítem `_meta`
con `desde`, `hasta`, `actualizado` y `total`. Las loterías que ya no vienen
(extraordinarios de hace más de un año) se borran.

Corre todos los días a las 3:00 a. m. de Colombia, como Lambda programada
con EventBridge Scheduler (`lambda_handler`). El servicio recarga la tabla
desde las 3:15. A mano:

    .venv\\Scripts\\python scripts/actualizar_historico.py            # actualiza
    .venv\\Scripts\\python scripts/actualizar_historico.py --estado   # solo consulta

Por qué el proxy: la API de resultados solo acepta IPs permitidas y la
Lambda sale por una IP de AWS que cambia (probado el 11 dic 2026: la
conexión directa se queda colgada). El backend de ventas sale por una IP
fija; es el mismo motivo de `/resultados/sorteos` y `/resultados/acumulados`.

Solo usa la biblioteca estándar y boto3 (los dos vienen en el runtime de
Python de Lambda): no importa nada de `app/`. Si se cambia el formato del
ítem, cambiar también `historico._desde_tabla`.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

import boto3

TABLA = os.environ.get("HISTORICO_TABLA", "asistente-ia-historico-resultados")
REGION = os.environ.get("AWS_REGION", "us-east-1")
URL = os.environ.get(
    "RESULTADOS_HISTORICO_URL",
    "https://pda1g4win0.execute-api.us-east-1.amazonaws.com/pro/api/v1/"
    "ventas-facilisimo/resultados/historico",
)
BOGOTA = timezone(timedelta(hours=-5))  # Colombia no tiene horario de verano
TIMEOUT_SEGUNDOS = 60


def descargar() -> dict:
    # La fuente exige `fecha` pero la ignora: siempre trae el último año.
    hoy = datetime.now(BOGOTA).strftime("%d-%m-%Y")
    req = urllib.request.Request(f"{URL}?fecha={hoy}", headers={"User-Agent": "facibot-historico"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEGUNDOS) as r:
        datos = json.loads(r.read().decode("utf-8"))
    if str(datos.get("estado")).lower() != "true":
        raise RuntimeError(f"La fuente respondió estado={datos.get('estado')}")
    return datos


def agrupar(datos: dict) -> dict[str, dict]:
    loterias: dict[str, dict] = {}
    for s in datos.get("sorteos") or []:
        numero = (s.get("numero_ganador") or "").strip()
        fecha = (s.get("fecha_sorteo") or "").strip()
        codigo = str(s.get("codigo_loteria") or "").strip()
        if not (numero.isdigit() and fecha and codigo):
            continue
        lot = loterias.setdefault(
            codigo, {"nombre": (s.get("nombre_loteria") or "").strip(), "sorteos": []}
        )
        lot["sorteos"].append([fecha, numero])
    for lot in loterias.values():
        lot["sorteos"].sort(key=lambda x: x[0], reverse=True)
    return loterias


def actualizar() -> dict:
    datos = descargar()
    loterias = agrupar(datos)
    total = sum(len(l["sorteos"]) for l in loterias.values())
    # Si la fuente viene casi vacía, no se pisa la tabla buena.
    if total < 1000:
        raise RuntimeError(f"La fuente trajo solo {total} sorteos: no se actualiza")

    tabla = boto3.resource("dynamodb", region_name=REGION).Table(TABLA)
    existentes = set()
    kwargs: dict = {"ProjectionExpression": "loteria"}
    while True:
        pagina = tabla.scan(**kwargs)
        existentes.update(i["loteria"] for i in pagina.get("Items", []))
        if "LastEvaluatedKey" not in pagina:
            break
        kwargs["ExclusiveStartKey"] = pagina["LastEvaluatedKey"]

    with tabla.batch_writer() as lote:
        for codigo, lot in loterias.items():
            lote.put_item(Item={
                "loteria": codigo,
                "nombre": lot["nombre"],
                "sorteos": json.dumps(lot["sorteos"]),
            })
        for codigo in existentes - set(loterias) - {"_meta"}:
            lote.delete_item(Key={"loteria": codigo})
        # El _meta va al final: el servicio no lee la tabla sin él.
        lote.put_item(Item={
            "loteria": "_meta",
            "desde": str(datos.get("fecha1") or ""),
            "hasta": str(datos.get("fecha2") or ""),
            "actualizado": datetime.now(BOGOTA).isoformat(timespec="seconds"),
            "total": total,
        })
    resumen = {"loterias": len(loterias), "sorteos": total,
               "borradas": len(existentes - set(loterias) - {"_meta"})}
    print(json.dumps(resumen))
    return resumen


def estado() -> None:
    tabla = boto3.resource("dynamodb", region_name=REGION).Table(TABLA)
    meta = tabla.get_item(Key={"loteria": "_meta"}).get("Item")
    print(json.dumps(meta, default=str, ensure_ascii=False) if meta else "La tabla no tiene _meta")


def lambda_handler(event, context):
    return actualizar()


if __name__ == "__main__":
    if "--estado" in sys.argv:
        estado()
    else:
        actualizar()
