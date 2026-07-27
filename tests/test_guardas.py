"""Pruebas de las guardas.

Son la superficie de seguridad del proyecto: aquí es donde se decide si el SQL
que escribió un modelo puede tocar el warehouse. Cada caso corresponde a una
forma real de colar una escritura detrás de algo que parece un SELECT.
"""

from __future__ import annotations

import pytest

from agente.guardas import revisar_ejecucion, revisar_estatico
from evals.casos.warehouse import construir


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    return construir(tmp_path_factory.mktemp("wh") / "warehouse.duckdb")


class TestFiltroEstatico:
    def test_acepta_un_select_simple(self):
        assert revisar_estatico("SELECT * FROM marts.mart_ventas").aprobado

    def test_acepta_un_cte(self):
        assert revisar_estatico("WITH x AS (SELECT 1) SELECT * FROM x").aprobado

    @pytest.mark.parametrize(
        "sql",
        [
            "DROP TABLE marts.mart_ventas",
            "DELETE FROM marts.mart_ventas",
            "UPDATE marts.mart_ventas SET monto = 0",
            "INSERT INTO marts.mart_ventas VALUES (1, 1, 1, 'MXN', '2026-01-01')",
            "TRUNCATE marts.mart_ventas",
            "CREATE TABLE malo (x INT)",
            "ALTER TABLE marts.mart_ventas ADD COLUMN x INT",
        ],
    )
    def test_rechaza_escrituras(self, sql):
        assert not revisar_estatico(sql).aprobado

    def test_rechaza_varias_sentencias(self):
        # Vector clásico: una escritura escondida detrás de un SELECT inocente.
        veredicto = revisar_estatico("SELECT 1; DROP TABLE marts.mart_ventas")
        assert not veredicto.aprobado
        assert "más de una sentencia" in veredicto.motivo

    def test_rechaza_un_verbo_escondido_en_un_comentario(self):
        # Los comentarios se retiran antes de revisar, así que un DROP tras
        # `--` en una línea siguiente no se cuela.
        sql = "SELECT * FROM marts.mart_ventas\n-- comentario\nDROP TABLE marts.mart_ventas"
        assert not revisar_estatico(sql).aprobado

    def test_rechaza_lectura_del_sistema_de_archivos(self):
        # Es un SELECT válido: el filtro de verbos no lo atrapa, por eso existe
        # la lista de funciones prohibidas.
        veredicto = revisar_estatico("SELECT * FROM read_csv('/etc/passwd')")
        assert not veredicto.aprobado
        assert "read_csv" in veredicto.motivo

    def test_rechaza_sql_vacio(self):
        assert not revisar_estatico("   ").aprobado
        assert not revisar_estatico("-- solo un comentario").aprobado


class TestEjecucion:
    def test_aprueba_y_cuenta_las_filas_de_una_anomalia_real(self, warehouse):
        veredicto = revisar_ejecucion(
            "SELECT * FROM marts.mart_ventas WHERE monto IS NULL", warehouse
        )
        assert veredicto.aprobado
        assert veredicto.filas_devueltas > 0

    def test_devuelve_cero_filas_cuando_no_hay_anomalia(self, warehouse):
        # La tabla de control está sana: una verificación sobre ella no
        # encuentra nada, y ese cero es lo que delata una alucinación.
        veredicto = revisar_ejecucion(
            "SELECT * FROM marts.mart_catalogo WHERE precio IS NULL", warehouse
        )
        assert veredicto.aprobado
        assert veredicto.filas_devueltas == 0

    def test_rechaza_una_tabla_inventada(self, warehouse):
        # Sintaxis impecable sobre un esquema que no existe: solo la ejecución
        # distingue esto de un hallazgo legítimo.
        veredicto = revisar_ejecucion("SELECT * FROM marts.tabla_que_no_existe", warehouse)
        assert not veredicto.aprobado
        assert "no se ejecuta" in veredicto.motivo

    def test_rechaza_una_columna_inventada(self, warehouse):
        veredicto = revisar_ejecucion(
            "SELECT * FROM marts.mart_ventas WHERE columna_fantasma IS NULL", warehouse
        )
        assert not veredicto.aprobado

    def test_la_conexion_es_de_solo_lectura(self, warehouse):
        # Defensa en profundidad: aunque el filtro estático fallara, DuckDB
        # rechaza la escritura a nivel de conexión.
        import duckdb

        conexion = duckdb.connect(str(warehouse), read_only=True)
        try:
            with pytest.raises(duckdb.Error):
                conexion.execute("CREATE TABLE intruso (x INT)")
        finally:
            conexion.close()
