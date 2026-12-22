from __future__ import annotations

from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook, load_workbook
from streamlit.testing.v1 import AppTest

from auditor_sped_integrado.modulo_subvencoes import gerar_relatorio_subvencoes, levantar_subvencoes, ler_depara
from auditor_sped_integrado.motor import inventariar_excel


def excel(abas):
    livro = Workbook()
    livro.remove(livro.active)
    for nome, linhas in abas.items():
        aba = livro.create_sheet(nome)
        for linha in linhas:
            aba.append(linha)
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


class SubvencoesTest(unittest.TestCase):
    def test_fluxo_ecf_sem_efd_contribuicoes(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            caminho = Path(pasta) / "ecf.xlsx"
            caminho.write_bytes(excel({
                "0010": [["Mês", "Ano", "CNPJ", "FORMA_TRIB", "FORMA_APUR"],
                         ["Dezembro", 2025, "12345678000190", "1", "T"]],
                "M300": [["Mês", "Ano", "CNPJ", "DT_FIN(M030)", "CODIGO", "DESCRICAO", "TIPO_LANCAMENTO", "VALOR"],
                         ["Dezembro", 2025, "12345678000190", "31122025", "82", "Subvenção", "E", 1000]],
            }))
            app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=30).run()
            app.radio[3].set_value("Informar caminho").run()
            next(c for c in app.text_input if "ECF" in c.label).set_value(str(caminho)).run()
            next(b for b in app.button if "Ler documentos" in b.label).click().run()
            self.assertFalse(app.exception)
            next(b for b in app.button if b.key == "executar_subv").click().run()
            self.assertFalse(app.exception)
            resultado = app.session_state["resultado_auditoria"]
            self.assertTrue(resultado["executado_subv"])
            self.assertIsNone(resultado["erro_subv"])
            self.assertTrue(resultado["relatorio_subv"])

    def test_rastreia_registros_sem_somar_fontes_ou_criar_credito(self):
        ecf = excel({
            "0010": [["Mês", "Ano", "CNPJ", "FORMA_TRIB", "FORMA_APUR", "FORMA_TRIB_PER"],
                     ["Dezembro", 2025, "12345678000190", "1", "T", "RRRR"]],
            "M300": [["Mês", "Ano", "CNPJ", "DT_FIN(M030)", "CODIGO", "DESCRICAO", "TIPO_LANCAMENTO", "VALOR"],
                     ["Dezembro", 2025, "12345678000190", "31122025", "82", "Exclusão de subvenção", "E", 1000],
                     ["Dezembro", 2018, "12345678000190", "31122018", "82", "Exclusão de subvenção", "E", 2000]],
        })
        icms = excel({"E111": [["Mês", "Ano", "CNPJ", "COD_AJ_APUR", "DESCR_COMPL_AJ", "VL_AJ_APUR"],
                                ["Dezembro", 2025, "12345678000190", "XX123", "Crédito presumido", 500]]})
        entradas = {"ECF": (ecf, "ecf.xlsx"), "EFD ICMS/IPI": (icms, "icms.xlsx")}
        inventario = [inventariar_excel(valor[0], tipo, valor[1], contar_linhas=False) for tipo, valor in entradas.items()]
        resultado = levantar_subvencoes(entradas, inventario, date(2026, 12, 14),
                                       ler_depara(b"codigo;tipo;inicio;fim\nXX123;credito presumido;2025-01;2025-12\n"))
        self.assertEqual(len(resultado["evidencias"]), 3)
        self.assertEqual({r["registro"] for r in resultado["evidencias"]}, {"0010", "M300", "E111"})
        self.assertEqual(resultado["qualidade"]["prazo_anterior"], 1)
        self.assertEqual(next(r for r in resultado["evidencias"] if r["registro"] == "E111")["estado"], "Código no de-para")
        relatorio = load_workbook(BytesIO(gerar_relatorio_subvencoes(resultado, date(2026, 12, 14))), read_only=True)
        self.assertEqual(relatorio.sheetnames, ["Resumo", "Memoria de evidencias", "Conferencia manual", "Confronto por periodo", "Conciliação mensal", "Movimentos ECD", "Cobertura e pendencias"])
        self.assertIn("nenhum crédito", str(relatorio["Resumo"]["B3"].value).lower())
        relatorio.close()

    def test_contas_candidatas_movimento_mensal_e_ecf_zero_nao_validam_credito(self):
        cnpj = "12345678000190"
        ecf = excel({"M300": [
            ["Mês", "Ano", "CNPJ", "DT_FIN(M030)", "CODIGO", "DESCRICAO", "TIPO_LANCAMENTO", "VALOR"],
            ["Dezembro", 2025, cnpj, "31032025", "29", "Subvenção", "E", 0],
            ["Dezembro", 2025, cnpj, "31032025", "29", "Subvenção", "E", 200],
        ]})
        ecd = excel({
            "I050": [["Mês", "Ano", "CNPJ", "COD_CTA", "CTA"],
                     ["Dezembro", 2025, cnpj, "63902", "RECEITA DE AL INVESTIMENTO"]],
            "I155": [["Mês", "Ano", "CNPJ", "DT_FIN(I150)", "COD_CTAC", "VL_DEB", "VL_CRED", "VL_SLD_FIN", "IND_DC_FIN"],
                     ["Dezembro", 2025, cnpj, "31032025", "63902", 0, 500, 500, "C"],
                     ["Dezembro", 2025, cnpj, "30042025", "63902", 0, 100, 600, "C"]],
            "I355": [["Mês", "Ano", "CNPJ", "DT_RES(I350)", "COD_CTA", "VL_CTA"],
                     ["Dezembro", 2025, cnpj, "31032025", "63902", 500]],
        })
        icms = excel({"E111": [["Mês", "Ano", "CNPJ", "COD_AJ_APUR", "DESCR_COMPL_AJ", "VL_AJ_APUR"],
                                ["Março", 2025, cnpj, "AL029999", "Crédito presumido", 500]]})
        entradas = {"ECF": (ecf, "ecf.xlsx"), "ECD": (ecd, "ecd.xlsx"), "EFD ICMS/IPI": (icms, "icms.xlsx")}
        inventario = [inventariar_excel(valor[0], tipo, valor[1], contar_linhas=False) for tipo, valor in entradas.items()]
        resultado = levantar_subvencoes(entradas, inventario, date(2026, 12, 14))
        confronto = next(item for item in resultado["confronto"] if item["ano"] == 2025)
        self.assertEqual(confronto["exclusoes_ecf_sinalizadas"], 1)
        self.assertEqual(confronto["referencias_ecf_sem_valor"], 1)
        self.assertEqual(confronto["meses_ecd_com_movimento"], 2)
        marco = next(item for item in resultado["conciliacao_mensal"] if item["competencia"] == "2025-03")
        self.assertEqual((marco["valor_e111"], marco["creditos_ecd"]), (500, 500))
        self.assertIn("pendente", marco["estado"])
        self.assertEqual(
            {(item["registro"], item["competencia"], item["valor_escriturado"])
             for item in resultado["evidencias"] if item["registro"] == "I355"},
            {("I355", "2025-03", 500)},
        )
        relatorio = load_workbook(BytesIO(gerar_relatorio_subvencoes(resultado, date(2026, 12, 14))), read_only=True)
        self.assertEqual(relatorio["Conciliação mensal"]["D2"].value, 500)
        self.assertEqual(relatorio["Movimentos ECD"]["F2"].value, 500)
        self.assertEqual(
            [r[6] for r in relatorio["Conferencia manual"].values if r[3] == "M300"],
            [200],
        )
        self.assertTrue(any(r[0] == "Arquivo recebido" and r[1] == "ECD" and r[2] == "ecd.xlsx"
                            for r in relatorio["Cobertura e pendencias"].values))
        relatorio.close()

    def test_depara_rejeita_duplicidade(self):
        with self.assertRaisesRegex(ValueError, "duplicado"):
            ler_depara(b"codigo;tipo\nXX123;credito\nXX123;outro\n")


if __name__ == "__main__":
    unittest.main()
