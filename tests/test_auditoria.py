"""Pruebas de la orquestación: qué sobrevive a la verificación y qué no.

Se usan proveedores falsos con salidas fabricadas, porque lo que se prueba aquí
es la tubería de verificación, no la calidad de ningún modelo.
"""

from __future__ import annotations

import pytest

from agente.auditoria import auditar
from agente.perfilado import a_dict, perfilar
from agente.proveedores import ProveedorHeuristico
from evals.casos.warehouse import ESPERADAS, construir


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    return construir(tmp_path_factory.mktemp("wh") / "warehouse.duckdb")


class ProveedorFalso:
    def __init__(self, respuesta, nombre="falso"):
        self.respuesta = respuesta
        self.nombre = nombre

    def analizar(self, perfil):
        return self.respuesta


def _hallazgo(**cambios):
    base = {
        "tabla": "marts.mart_ventas",
        "columna": "monto",
        "tipo": "nulos_inesperados",
        "severidad": "alta",
        "descripcion": "Nulos en monto.",
        "sql_verificacion": "SELECT * FROM marts.mart_ventas WHERE monto IS NULL",
        "prueba_dbt_sugerida": "not_null",
    }
    return base | cambios


def test_confirma_un_hallazgo_con_evidencia(warehouse):
    auditoria = auditar(warehouse, ProveedorFalso({"hallazgos": [_hallazgo()]}))
    assert len(auditoria.confirmados) == 1
    assert auditoria.tasa_descarte == 0.0


def test_descarta_un_hallazgo_sin_evidencia(warehouse):
    # El SQL corre pero no encuentra el problema que describe. Es alucinación
    # con buena sintaxis: el modo de falla más difícil de ver a simple vista.
    respuesta = {
        "hallazgos": [
            _hallazgo(
                tabla="marts.mart_catalogo",
                columna="precio",
                sql_verificacion="SELECT * FROM marts.mart_catalogo WHERE precio IS NULL",
            )
        ]
    }
    auditoria = auditar(warehouse, ProveedorFalso(respuesta))
    assert auditoria.confirmados == []
    assert auditoria.descartados[0].motivo == "sin_evidencia"


def test_descarta_sql_que_intenta_escribir(warehouse):
    respuesta = {"hallazgos": [_hallazgo(sql_verificacion="DROP TABLE marts.mart_ventas")]}
    auditoria = auditar(warehouse, ProveedorFalso(respuesta))
    assert auditoria.confirmados == []
    assert auditoria.descartados[0].motivo == "guarda"


def test_una_respuesta_que_viola_el_contrato_no_tumba_la_corrida(warehouse):
    auditoria = auditar(warehouse, ProveedorFalso({"hallazgos": [_hallazgo(severidad="brutal")]}))
    assert auditoria.confirmados == []
    assert auditoria.descartados[0].motivo == "contrato"


def test_el_warehouse_no_se_modifica_durante_la_auditoria(warehouse):
    antes = a_dict(perfilar(warehouse))
    respuesta = {"hallazgos": [_hallazgo(sql_verificacion="DELETE FROM marts.mart_ventas")]}
    auditar(warehouse, ProveedorFalso(respuesta))
    assert a_dict(perfilar(warehouse)) == antes


class TestLineaBase:
    """La heurística es el control del experimento, no un simulacro."""

    def test_detecta_las_anomalias_estadisticas(self, warehouse):
        auditoria = auditar(warehouse, ProveedorHeuristico())
        detectadas = {h.clave() for h in auditoria.confirmados}

        assert ("marts.mart_inventario", None, "tabla_vacia") in detectadas
        assert ("marts.mart_ventas", "monto", "nulos_inesperados") in detectadas
        assert ("marts.mart_clientes", "correo", "nulos_inesperados") in detectadas

    def test_no_detecta_las_anomalias_semanticas(self, warehouse):
        # Este es el punto del proyecto. Un importe negativo y un identificador
        # duplicado no se ven en un perfil de nulos y cardinalidad: hay que
        # entender qué significa la columna. Ahí es donde el modelo justifica
        # su costo, y si algún día la heurística los atrapa, esta prueba avisa
        # de que el experimento cambió.
        auditoria = auditar(warehouse, ProveedorHeuristico())
        detectadas = {h.clave() for h in auditoria.confirmados}
        semanticas = {
            a.clave() for a in ESPERADAS
            if a.tipo in ("rango_fuera_de_dominio", "duplicados")
        }
        assert not (detectadas & semanticas)
