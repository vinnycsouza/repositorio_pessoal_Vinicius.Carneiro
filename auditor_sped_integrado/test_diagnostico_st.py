from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from auditor_sped_integrado.diagnostico_st import (
    diagnosticar_st_c100, diagnosticar_st_c170, diagnosticar_st_c190,
    diagnosticar_vendas_st_c170, diagnosticar_vendas_st_c175,
)
from auditor_sped_integrado.conferencia_nfe import ConferenciaNFe


class DiagnosticoSTTest(unittest.TestCase):
    def test_c170_cache_da_preanalise_preserva_valores_duplicidade_e_origem(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "contribuicoes.xlsx"
            base = {
                "Mês": "Agosto", "Ano": 2023,
                "CNPJ Estabelecimento(C010)": "10693312000181",
                "Indicador de Operação(C100)": 1, "Situação(C100)": "00",
                "CFOP": 5405, "CST de Pis": "01", "CST de Cofins": "01",
                "Chave(C100)": "51230810693312000181550010000000011000000000",
                "Numeração Sequencial": 1, "Valor Total do Produto": 100,
                "Valor de Desconto": 0, "Base de Pis": 100,
                "Alíquota de Pis": 1.65, "Valor de Pis": 1.65,
                "Base de Cofins": 100, "Alíquota de Cofins": 7.6,
                "Valor de Cofins": 7.6,
            }
            with pd.ExcelWriter(arquivo) as livro:
                pd.DataFrame([base, {**base, "CFOP": 5102}]).to_excel(
                    livro, sheet_name="C170 - Itens", index=False,
                )
                pd.DataFrame([base]).to_excel(
                    livro, sheet_name="C170 - Itens--2", index=False,
                )
            candidatos = {}
            diagnosticar_vendas_st_c170(arquivo, capturar_candidatos=candidatos)
            self.assertEqual(
                [len(item["linhas"]) for item in candidatos.values()], [1, 1],
            )
            with ConferenciaNFe() as conferencia:
                direto = diagnosticar_vendas_st_c170(arquivo, coletor_nfe=conferencia)
                notas_diretas = list(conferencia.linhas())
            with ConferenciaNFe() as conferencia:
                reaproveitado = diagnosticar_vendas_st_c170(
                    arquivo, coletor_nfe=conferencia, candidatos_cache=candidatos,
                )
                notas_reaproveitadas = list(conferencia.linhas())
            pd.testing.assert_frame_equal(direto, reaproveitado)
            self.assertEqual(notas_diretas, notas_reaproveitadas)
            self.assertEqual(direto["registros_duplicados_entre_abas"].sum(), 1)
            self.assertEqual(direto.iloc[0]["primeira_linha_c175"], 2)

    def test_c190_quantifica_sem_somar_ao_c170(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "icms.xlsx"
            pd.DataFrame([{
                "Mês": "Agosto", "Ano": 2023, "CNPJ": "10693312000181",
                "Indicador de Operação(C100)": 0, "CFOP": 1403, "Valor de Icms ST": 8.75,
            }]).to_excel(arquivo, sheet_name="C190 - Analítico", index=False)
            resultado = diagnosticar_st_c190(arquivo)
            self.assertEqual(resultado["registros_c190"].sum(), 1)
            self.assertAlmostEqual(resultado["valor_icms_st_destacado"].sum(), 8.75)

    def test_c175_separa_tributado_de_aliquota_zero(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "contribuicoes.xlsx"
            base = {
                "Mês": "Agosto", "Ano": 2023, "CNPJ Estabelecimento(C010)": "10693312000181",
                "Situação(C100)": "00", "CFOP": 5405, "Valor da Operação": 100,
                "Chave(C100)": "51230810693312000181550010000000011000000000",
                "Valor do Desconto": 0,
                "CST PIS": "01", "Valor BC PIS": 100, "Aliquota PIS perc.": 1.65, "Valor PIS": 1.65,
                "CST COFINS": "01", "Valor BC COFINS": 100, "Aliquota COFINS perc.": 7.6, "Valor COFINS": 7.6,
            }
            with pd.ExcelWriter(arquivo) as livro:
                pd.DataFrame([base]).to_excel(livro, sheet_name="C175 - Analítico", index=False)
                pd.DataFrame([{**base, "CST PIS": "04", "CST COFINS": "04", "Valor PIS": 0,
                               "Valor COFINS": 0}, {**base, "CFOP": 5102}, base]).to_excel(
                                   livro, sheet_name="C175 - Analítico--2", index=False)
            with ConferenciaNFe() as conferencia:
                resultado = diagnosticar_vendas_st_c175(arquivo, coletor_nfe=conferencia)
                notas = list(conferencia.linhas())
            self.assertEqual(resultado["registros_c175"].sum(), 2)
            self.assertEqual(set(resultado["cst_pis"]), {"01", "04"})
            self.assertAlmostEqual(resultado["valor_pis"].sum(), 1.65)
            self.assertEqual(resultado["registros_duplicados_entre_abas"].sum(), 1)
            self.assertEqual(resultado.attrs["cobertura_mensal"], {"2023-08": 4})
            self.assertEqual(len(notas), 1)
            self.assertEqual(notas[0][10], 1)  # Uma linha válida; a cópia não aumenta o valor.
            self.assertEqual(notas[0][18], 1)

    def test_c100_le_aba_de_continuacao(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "contribuicoes.xlsx"
            base = {
                "Mês": "Agosto", "Ano": 2023, "CNPJ Estabelecimento(C010)": "10693312000181",
                "Indicador de Operação": 0, "Situação": "00", "Valor de ICMS - ST": 12.34,
            }
            with pd.ExcelWriter(arquivo) as livro:
                pd.DataFrame([{**base, "Valor de ICMS - ST": 0}]).to_excel(livro, sheet_name="C100 - Nota Fiscal", index=False)
                pd.DataFrame([base, {**base, "Situação": "02"}]).to_excel(livro, sheet_name="C100 - Nota Fiscal--2", index=False)
            resultado = diagnosticar_st_c100(arquivo)
            self.assertEqual(resultado["documentos_com_st"].sum(), 1)
            self.assertAlmostEqual(resultado["valor_icms_st_destacado"].sum(), 12.34)
            self.assertEqual(resultado.iloc[0]["aba"], "C100 - Nota Fiscal--2")

    def test_aliquota_ausente_so_recebe_valor_informado(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "sem_cofins.xlsx"
            pd.DataFrame([{
                "Mês": "Janeiro", "Ano": 2025, "CNPJ Estabelecimento(C010)": "10693312000181",
                "Situação(C100)": "00", "CFOP": 5405,
                "Chave(C100)": "51250110693312000181550010000000011000000000",
                "Valor da Operação": 100, "Valor do Desconto": 0,
                "CST PIS": "01", "Valor BC PIS": 100, "Aliquota PIS perc.": 1.65,
                "Valor PIS": 1.65, "CST COFINS": "01", "Valor BC COFINS": 100,
                "Aliquota COFINS perc.": None, "Valor COFINS": 7.6,
            }]).to_excel(arquivo, sheet_name="C175", index=False)
            pendente = diagnosticar_vendas_st_c175(arquivo).iloc[0]
            self.assertEqual(pendente["fonte_aliquota_cofins"], "Ausente")
            with ConferenciaNFe() as conferencia:
                preenchido = diagnosticar_vendas_st_c175(
                    arquivo, coletor_nfe=conferencia,
                    aliquotas_informadas={("2025-01", "10693312000181", 1.65, None): (0.65, 7.6)},
                ).iloc[0]
                nota = list(conferencia.linhas())[0]
            self.assertEqual(preenchido["aliquota_pis"], 1.65)
            self.assertEqual(preenchido["aliquota_cofins"], 7.6)
            self.assertEqual(preenchido["fonte_aliquota_pis"], "C175")
            self.assertEqual(preenchido["fonte_aliquota_cofins"], "Informada pelo usuário")
            self.assertEqual(nota[-1], "Informada pelo usuário")

    def test_soma_entradas_e_separa_transferencias(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as pasta:
            arquivo = Path(pasta) / "contribuicoes.xlsx"
            comum = {
                "Mês": "Agosto", "Ano": 2023, "CNPJ Estabelecimento(C010)": "10693312000181",
                "Indicador de Operação(C100)": 0, "Situação(C100)": "00",
            }
            linhas = [
                {**comum, "CFOP": 1403, "Valor de Icms ST": 10.25},
                {**comum, "CFOP": 1403, "Valor de Icms ST": 2.10},
                {**comum, "CFOP": 1409, "Valor de Icms ST": 5.00},
                {**comum, "CFOP": 5405, "Indicador de Operação(C100)": 1, "Valor de Icms ST": 100.00},
                {**comum, "CFOP": 1403, "Situação(C100)": "02", "Valor de Icms ST": 100.00},
            ]
            with pd.ExcelWriter(arquivo) as livro:
                pd.DataFrame({"Mês": ["Agosto"], "Ano": [2023], "COD_INC_TRIB": [1]}).to_excel(livro, sheet_name="0110", index=False)
                pd.DataFrame(linhas).to_excel(livro, sheet_name="C170 - Itens da Nota", index=False)
            resultado = diagnosticar_st_c170(arquivo)
            self.assertEqual(resultado["itens_com_st"].sum(), 3)
            self.assertAlmostEqual(resultado["valor_icms_st_destacado"].sum(), 17.35)
            self.assertEqual(resultado.set_index("cfop").loc["1409", "tipo_operacao"], "Transferência")
            self.assertEqual(set(resultado["regime_0110"]), {"1"})


if __name__ == "__main__":
    unittest.main()
