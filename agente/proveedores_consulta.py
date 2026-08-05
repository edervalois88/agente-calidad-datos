"""Proveedores de interpretación: convierten una pregunta en intención cruda.

Mismo patrón que `proveedores.py`: un modelo real y una línea base determinista
que es el control del experimento. Sin la línea base, "el modelo interpretó 18
de 20 preguntas" no dice nada, porque no se sabe cuántas resolvería un puñado
de palabras clave.

Ninguno de los dos produce SQL. Producen una elección dentro del catálogo
declarado, y esa elección todavía tiene que sobrevivir a la validación.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Protocol

from agente.semantica import DIMENSIONES, METRICAS, MODELO

MODELO_POR_DEFECTO = "claude-sonnet-5"
API_URL = "https://api.anthropic.com/v1/messages"
VERSION_API = "2023-06-01"

INSTRUCCIONES = """\
Traduces preguntas de negocio a una intención estructurada sobre un almacén de
datos ya modelado. NO escribes SQL.

Reglas:
1. Responde SOLO con un objeto JSON. Sin texto alrededor.
2. Si la pregunta SÍ se puede responder con el catálogo:
   {"metrica": "...", "dimensiones": [...], "filtros": [
      {"dimension": "...", "operador": "...", "valores": [...]}], "limite": 50}
3. Si la pregunta NO se puede responder con el catálogo, responde exactamente:
   {"abstencion": true}
4. Usa exclusivamente los nombres del catálogo. No inventes métricas,
   dimensiones ni operadores.
5. Prefiere la métrica con recorte propio cuando exista. Si preguntan por
   inflación, usa `inflacion_promedio`, no `valor_promedio` con un filtro.
6. Abstente ante una pregunta ambigua o fuera de dominio. Una respuesta
   aproximada sobre datos financieros es peor que ninguna respuesta.
"""


class ProveedorConsulta(Protocol):
    nombre: str

    def interpretar(self, pregunta: str) -> dict[str, Any] | None:
        """Devuelve la intención cruda, o None para abstenerse."""


def _normalizar(texto: str) -> str:
    """Minúsculas y sin acentos: quien pregunta escribe 'inflacion' o 'inflación'."""
    plano = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


class ProveedorLexico:
    """Línea base determinista. Sin red, sin credenciales, sin variación.

    Cubre lo que un mapeo de palabras clave puede cubrir: reconoce la métrica
    por sus sinónimos y detecta agrupamientos y filtros evidentes. Lo que se le
    escapa —una pregunta con la métrica implícita, un sinónimo que nadie
    anticipó, una condición expresada de forma indirecta— es exactamente lo que
    debería justificar el costo del modelo.
    """

    nombre = "lexico"

    # Códigos ISO alfa-3 que el catálogo puede filtrar, con las formas en que
    # la gente los escribe.
    PAISES = {
        "MEX": ("mexico", "méxico", "mx"),
        "USA": ("estados unidos", "eeuu", "usa"),
        "BRA": ("brasil",),
        "CHL": ("chile",),
        "COL": ("colombia",),
    }

    def interpretar(self, pregunta: str) -> dict[str, Any] | None:
        texto = _normalizar(pregunta)

        metrica = self._detectar_metrica(texto)
        if metrica is None:
            return None

        # Una métrica genérica —promedio, máximo, conteo— no dice sobre QUÉ se
        # calcula. Sin un ancla del dominio, "¿cuántas sucursales hay?" y
        # "¿cuántas observaciones hay?" son la misma cadena para un mapeo de
        # palabras clave, y la primera se respondería con el conteo de la
        # segunda: un número correcto contestando la pregunta equivocada.
        #
        # Las métricas con recorte propio no necesitan ancla porque el recorte
        # ya la trae: quien dice "inflación" ya nombró el dominio.
        if METRICAS[metrica].filtro_indicador is None and not self._tiene_ancla(texto):
            return None

        intencion: dict[str, Any] = {"metrica": metrica, "dimensiones": [], "filtros": []}

        # Solo se agrupa cuando la pregunta lo pide explícitamente con "por X".
        # Agrupar por defecto convertiría "inflación en México" en una tabla
        # por país, que no es lo que se preguntó.
        for dimension in ("pais", "anio", "categoria"):
            formas = (dimension, *DIMENSIONES[dimension].sinonimos)
            if any(f"por {_normalizar(f)}" in texto for f in formas):
                intencion["dimensiones"].append(dimension)

        for codigo, formas in self.PAISES.items():
            if any(_normalizar(f) in texto for f in formas):
                intencion["filtros"].append(
                    {"dimension": "pais", "operador": "igual", "valores": [codigo]}
                )
                break

        anios = [int(a) for a in re.findall(r"\b((?:19|20)\d{2})\b", pregunta)]
        if len(anios) >= 2:
            intencion["filtros"].append(
                {"dimension": "anio", "operador": "entre", "valores": [min(anios), max(anios)]}
            )
        elif len(anios) == 1:
            intencion["filtros"].append(
                {"dimension": "anio", "operador": "igual", "valores": [anios[0]]}
            )

        return intencion

    def _tiene_ancla(self, texto: str) -> bool:
        """¿La pregunta menciona algo que exista en el catálogo?

        Vale como ancla un país conocido, un año de cuatro dígitos, o el
        sinónimo de alguna dimensión. Es una prueba deliberadamente estricta:
        ante la duda, la línea base se abstiene.
        """
        if any(_normalizar(f) in texto for formas in self.PAISES.values() for f in formas):
            return True
        if re.search(r"\b(?:19|20)\d{2}\b", texto):
            return True
        return any(
            _normalizar(sinonimo) in texto
            for dimension in DIMENSIONES.values()
            for sinonimo in dimension.sinonimos
        )

    def _detectar_metrica(self, texto: str) -> str | None:
        # Las métricas con recorte propio se prueban primero: quien pregunta
        # por inflación quiere `inflacion_promedio`, no el promedio de todo.
        con_recorte = [m for m in METRICAS.values() if m.filtro_indicador]
        sin_recorte = [m for m in METRICAS.values() if not m.filtro_indicador]

        for metrica in (*con_recorte, *sin_recorte):
            for sinonimo in metrica.sinonimos:
                if _normalizar(sinonimo) in texto:
                    return metrica.nombre
        return None


class ProveedorClaude:
    """Interpretación con la API de Anthropic. Requiere ANTHROPIC_API_KEY."""

    nombre = "claude"

    def __init__(self, modelo: str = MODELO_POR_DEFECTO, api_key: str | None = None):
        self.modelo = modelo
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("Falta ANTHROPIC_API_KEY para usar el proveedor de Claude.")

    def interpretar(self, pregunta: str) -> dict[str, Any] | None:
        cuerpo = json.dumps(
            {
                "model": self.modelo,
                "max_tokens": 1024,
                "system": f"{INSTRUCCIONES}\n\n{MODELO.describir()}",
                "messages": [{"role": "user", "content": pregunta}],
            }
        ).encode("utf-8")

        peticion = urllib.request.Request(
            API_URL,
            data=cuerpo,
            headers={
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": VERSION_API,
            },
        )

        try:
            with urllib.request.urlopen(peticion, timeout=60) as respuesta:
                datos = json.loads(respuesta.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Falló la llamada a la API: {error}") from error

        texto = "".join(bloque.get("text", "") for bloque in datos.get("content", []))
        try:
            bruto = json.loads(texto.strip())
        except json.JSONDecodeError:
            # Una respuesta que no es JSON es un incumplimiento del contrato.
            # Se trata como abstención en vez de intentar rescatarla con
            # expresiones regulares: adivinar lo que quiso decir el modelo es
            # justo la clase de atajo que produce números equivocados.
            return None

        if not isinstance(bruto, dict) or bruto.get("abstencion") is True:
            return None
        return bruto


def crear(nombre: str) -> ProveedorConsulta:
    if nombre == "lexico":
        return ProveedorLexico()
    if nombre == "claude":
        return ProveedorClaude()
    raise ValueError(f"Proveedor de consulta desconocido: {nombre!r}")
