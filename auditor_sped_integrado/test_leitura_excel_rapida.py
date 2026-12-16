from __future__ import annotations

from io import BytesIO
from itertools import islice
import unittest

from openpyxl import Workbook, load_workbook

from auditor_sped_integrado.leitura_excel_rapida import iterar_linhas


class LeituraExcelRapidaTest(unittest.TestCase):
    def test_preserva_posicao_celulas_vazias_e_linhas_ausentes(self):
        livro = Workbook()
        aba = livro.active
        aba.title = "C170 - Itens"
        aba.append(["Mês", "Ano", "CFOP", "Valor"])
        aba.append(["Janeiro", "2022", None, 12.5])
        aba["A4"] = "Fevereiro"
        aba["B4"] = "2022"
        aba["C4"] = "5405"
        aba["D4"] = 0
        aba["A5"] = "Março"
        saida = BytesIO()
        livro.save(saida)
        dados = saida.getvalue()
        leitura = load_workbook(BytesIO(dados), read_only=True, data_only=True)
        try:
            leitura.active.reset_dimensions()
            esperado = list(islice(leitura.active.iter_rows(values_only=True), 5))
            obtido = list(islice(iterar_linhas(dados, leitura, leitura.active.title), 5))
            largura = len(esperado[0])
            esperado_com_colunas = [tuple(linha) + (None,) * (largura - len(linha)) for linha in esperado]
            self.assertEqual(obtido, esperado_com_colunas)
            selecionadas = list(islice(iterar_linhas(
                dados, leitura, leitura.active.title,
                selecionar_colunas=lambda cabecalho: {0, 2},
            ), 5))
            self.assertEqual(selecionadas[0], esperado[0])
            self.assertEqual(selecionadas[3], ("Fevereiro", None, "5405", None))
            self.assertEqual(selecionadas[4], ("Março", None, None, None))
        finally:
            leitura.close()


if __name__ == "__main__":
    unittest.main()
