"""Proveedores del agente: el modelo real y una línea base determinista.

Dos implementaciones del mismo contrato:

- `ProveedorClaude` llama a la API de Anthropic. Es el agente de verdad.
- `ProveedorHeuristico` aplica reglas fijas sobre el perfil. No usa red ni
  credenciales.

La línea base no es un simulacro para que CI pase: es el control del
experimento. Sin ella, "el agente detectó 8 de 10 anomalías" no significa nada,
porque no se sabe cuántas detectaría un puñado de umbrales. Las evaluaciones
corren ambos y comparan, que es la única forma de justificar el costo del
modelo.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Protocol

MODELO_POR_DEFECTO = "claude-sonnet-5"
API_URL = "https://api.anthropic.com/v1/messages"
VERSION_API = "2023-06-01"

INSTRUCCIONES = """\
Eres un ingeniero de calidad de datos. Recibes el perfil estadístico de las
tablas de un warehouse y debes identificar anomalías reales.

Reglas:
1. Responde SOLO con un objeto JSON: {"hallazgos": [...]}. Sin texto alrededor.
2. Cada hallazgo lleva: tabla, columna (o null), tipo, severidad, descripcion,
   sql_verificacion, prueba_dbt_sugerida.
3. `tipo` debe ser uno de: nulos_inesperados, cardinalidad_sospechosa,
   rango_fuera_de_dominio, tabla_vacia, cobertura_insuficiente, duplicados.
4. `severidad` debe ser una de: critica, alta, media, baja.
5. `sql_verificacion` es una consulta SELECT que devuelve CERO filas cuando el
   dato está sano, igual que una prueba singular de dbt. Solo SELECT: nada de
   INSERT, UPDATE, DELETE, DROP ni lectura de archivos.
6. Usa exclusivamente las tablas y columnas que aparecen en el perfil. No
   inventes nombres.
7. Si el perfil no muestra anomalías, devuelve {"hallazgos": []}. Reportar algo
   dudoso para parecer útil es peor que no reportar nada.
"""


class Proveedor(Protocol):
    nombre: str

    def analizar(self, perfil: list[dict]) -> object:
        """Devuelve la respuesta cruda, aún sin validar contra el contrato."""


class ProveedorHeuristico:
    """Línea base determinista. Sin red, sin credenciales, sin variación.

    Cubre lo que un conjunto de umbrales puede cubrir. Lo que se le escapa
    —correlaciones entre columnas, dominios semánticos, plausibilidad de un
    valor para su significado— es exactamente donde debe justificarse el modelo.
    """

    nombre = "heuristico"

    def __init__(self, umbral_nulos: float = 0.20, minimo_filas: int = 1):
        self.umbral_nulos = umbral_nulos
        self.minimo_filas = minimo_filas

    def analizar(self, perfil: list[dict]) -> object:
        hallazgos: list[dict] = []

        for tabla in perfil:
            ruta = f"{tabla['esquema']}.{tabla['nombre']}"
            citada = f'"{tabla["esquema"]}"."{tabla["nombre"]}"'

            if tabla["filas"] < self.minimo_filas:
                hallazgos.append(
                    {
                        "tabla": ruta,
                        "columna": None,
                        "tipo": "tabla_vacia",
                        "severidad": "critica",
                        "descripcion": f"La tabla {ruta} no tiene filas.",
                        "sql_verificacion": f"SELECT 1 WHERE (SELECT count(*) FROM {citada}) = 0",
                        "prueba_dbt_sugerida": (
                            f"Agregar dbt_utils.expression_is_true o una prueba singular que "
                            f"falle cuando {ruta} quede vacía."
                        ),
                    }
                )
                continue

            for columna in tabla["columnas"]:
                nombre = columna["nombre"]
                if columna["tasa_nulos"] > self.umbral_nulos:
                    hallazgos.append(
                        {
                            "tabla": ruta,
                            "columna": nombre,
                            "tipo": "nulos_inesperados",
                            "severidad": "alta" if columna["tasa_nulos"] > 0.5 else "media",
                            "descripcion": (
                                f"{nombre} tiene {columna['tasa_nulos']:.1%} de valores nulos."
                            ),
                            "sql_verificacion": (
                                f'SELECT * FROM {citada} WHERE "{nombre}" IS NULL'
                            ),
                            "prueba_dbt_sugerida": f"not_null sobre {ruta}.{nombre}",
                        }
                    )

                # Una columna con un solo valor distinto en muchas filas suele
                # ser una carga que se quedó a medias o un default que se coló.
                if columna["distintos"] == 1 and tabla["filas"] > 10:
                    hallazgos.append(
                        {
                            "tabla": ruta,
                            "columna": nombre,
                            "tipo": "cardinalidad_sospechosa",
                            "severidad": "media",
                            "descripcion": (
                                f"{nombre} tiene un único valor distinto en "
                                f"{tabla['filas']} filas."
                            ),
                            "sql_verificacion": (
                                f'SELECT 1 WHERE (SELECT count(DISTINCT "{nombre}") '
                                f"FROM {citada}) = 1"
                            ),
                            "prueba_dbt_sugerida": (
                                f"Revisar si {ruta}.{nombre} debería tener variación; "
                                f"si no, considerar eliminarla del modelo."
                            ),
                        }
                    )

        return {"hallazgos": hallazgos}


class ProveedorClaude:
    """Agente real contra la API de Anthropic.

    Usa `urllib` en vez del SDK: es una sola llamada HTTP y no justifica una
    dependencia que arrastra su propio árbol de versiones.
    """

    nombre = "claude"

    def __init__(self, modelo: str | None = None, api_key: str | None = None):
        self.modelo = modelo or os.environ.get("ANTHROPIC_MODEL", MODELO_POR_DEFECTO)
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    @property
    def disponible(self) -> bool:
        return bool(self.api_key)

    def analizar(self, perfil: list[dict]) -> object:
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY no está configurada.")

        cuerpo = json.dumps(
            {
                "model": self.modelo,
                "max_tokens": 4096,
                # Temperatura cero: dos corridas sobre el mismo perfil deben dar
                # el mismo resultado, o las métricas de evaluación no comparan
                # nada estable entre commits.
                "temperature": 0,
                "system": INSTRUCCIONES,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Perfil del warehouse:\n\n"
                            f"{json.dumps(perfil, ensure_ascii=False, indent=2)}"
                        ),
                    }
                ],
            }
        ).encode("utf-8")

        peticion = urllib.request.Request(
            API_URL,
            data=cuerpo,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": VERSION_API,
                "content-type": "application/json",
            },
        )

        try:
            with urllib.request.urlopen(peticion, timeout=120) as respuesta:
                payload = json.loads(respuesta.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detalle = error.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"La API respondió {error.code}: {detalle}") from error

        return _extraer_json(payload)


def _extraer_json(payload: dict) -> object:
    """Saca el JSON del bloque de texto de la respuesta.

    Un modelo puede envolver el objeto en cercas de código pese a la
    instrucción; se tolera esa forma y se rechaza cualquier otra.
    """
    bloques = payload.get("content") or []
    texto = "".join(b.get("text", "") for b in bloques if b.get("type") == "text").strip()

    if texto.startswith("```"):
        texto = texto.split("```")[1]
        if texto.startswith("json"):
            texto = texto[4:]
        texto = texto.strip()

    try:
        return json.loads(texto)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"El modelo no devolvió JSON válido: {texto[:200]}") from error


def crear(nombre: str) -> Proveedor:
    if nombre == "heuristico":
        return ProveedorHeuristico()
    if nombre == "claude":
        return ProveedorClaude()
    raise ValueError(f"Proveedor desconocido: {nombre}. Usa 'heuristico' o 'claude'.")
