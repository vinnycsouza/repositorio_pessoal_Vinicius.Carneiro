"""Pré-diagnóstico documental de subvenções nos Excel do Sysconv.

Valores de ajustes, saldos e lançamentos são evidências de escrituração,
não uma base de crédito nem uma soma entre fontes de granularidades distintas.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
import csv
import re
import unicodedata

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from auditor_sped_integrado.prazo import classificar_competencia


REGRA = "SUBVENCOES_SPED_PRE_DIAGNOSTICO"
PADRAO = re.compile(r"SUBVEN|INCENTIV|PRESUMID|OUTORGAD|RESERVA", re.I)
PADRAO_CONTA = re.compile(r"SUBVEN|INCENTIV|PRESUMID|OUTORGAD|RESERVA|RECEITA.*INVESTIMENT", re.I)
MESES = {nome: indice for indice, nome in enumerate(
    "janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro".split(), 1
)}
COLUNAS = (
    "fonte", "registro", "arquivo", "sha256", "aba", "linha", "cnpj", "competencia",
    "ano", "codigo", "descricao", "valor_escriturado", "natureza", "estado", "motivo",
)


def _fonte(valor):
    return BytesIO(valor) if isinstance(valor, bytes) else Path(valor)


def _texto(valor) -> str:
    return "" if valor is None else str(valor).strip()


def _normalizar(valor) -> str:
    return unicodedata.normalize("NFKD", _texto(valor)).encode("ascii", "ignore").decode().upper()


def _numero(valor):
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = _texto(valor).replace(" ", "")
    if not texto:
        return None
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return None


def _data(valor):
    if isinstance(valor, (date, datetime)):
        return valor.date() if isinstance(valor, datetime) else valor
    digitos = re.sub(r"\D", "", _texto(valor))
    if len(digitos) != 8:
        return None
    for formato in ("%d%m%Y", "%Y%m%d"):
        try:
            return datetime.strptime(digitos, formato).date()
        except ValueError:
            pass
    return None


def _periodo(mes, ano, data_fim=None):
    data = _data(data_fim)
    if data:
        return f"{data.year:04d}-{data.month:02d}", data.year
    mes_txt = _normalizar(mes).lower()
    numero_mes = MESES.get(mes_txt, int(mes_txt) if mes_txt.isdigit() else None)
    ano_txt = _texto(ano).removesuffix(".0")
    if not ano_txt.isdigit() or len(ano_txt) != 4 or not numero_mes or not 1 <= numero_mes <= 12:
        return "", None
    return f"{ano_txt}-{numero_mes:02d}", int(ano_txt)


def _celula(linha, colunas, *nomes, deslocamento=0):
    for nome in nomes:
        indice = colunas.get(_normalizar(nome))
        if indice is not None and indice + deslocamento < len(linha):
            return linha[indice + deslocamento]
    return None


def ler_depara(csv_bytes: bytes | None) -> dict:
    """Somente códigos explicitamente classificados pelo revisor são mapeados."""
    if not csv_bytes:
        return {}
    conteudo = csv_bytes.decode("utf-8-sig")
    separador = ";" if conteudo.splitlines()[0].count(";") >= conteudo.splitlines()[0].count(",") else ","
    leitor = csv.DictReader(conteudo.splitlines(), delimiter=separador)
    if not leitor.fieldnames or not {"codigo", "tipo"}.issubset({_normalizar(c).lower() for c in leitor.fieldnames}):
        raise ValueError("De-para CSV precisa das colunas codigo e tipo; opcionalmente uf, inicio, fim e descricao.")
    mapeamento = {}
    for linha in leitor:
        item = {_normalizar(k).lower(): _texto(v) for k, v in linha.items() if k}
        codigo = item.get("codigo", "").upper()
        if not codigo:
            continue
        uf = item.get("uf", "").upper()
        if uf:
            raise ValueError("De-para por UF requer UF documental do ajuste; nesta versão use apenas códigos sem UF.")
        chave = (codigo, uf)
        if chave in mapeamento:
            raise ValueError(f"Código duplicado no de-para: {codigo}/{uf or 'todas as UFs'}")
        mapeamento[chave] = item
    return mapeamento


def _classificar_codigo(codigo, competencia, cnpj, mapeamento):
    uf = ""
    digitos = re.sub(r"\D", "", cnpj)
    # CNPJ não codifica UF; só uma classificação geral é segura sem UF documental.
    item = mapeamento.get((_texto(codigo).upper(), uf))
    if not item:
        return None
    if item.get("inicio") and competencia < item["inicio"]:
        return None
    if item.get("fim") and competencia > item["fim"]:
        return None
    return item


def _iterar_abas(entrada, prefixos):
    livro = load_workbook(_fonte(entrada[0]), read_only=True, data_only=True)
    try:
        for nome in livro.sheetnames:
            if not any(nome.casefold().startswith(p.casefold()) for p in prefixos):
                continue
            aba = livro[nome]
            aba.reset_dimensions()  # Sysconv pode declarar dimensão incorreta.
            linhas = aba.iter_rows(values_only=True)
            cabecalho = next(linhas, None)
            if not cabecalho:
                continue
            colunas = {_normalizar(valor): indice for indice, valor in enumerate(cabecalho) if _texto(valor)}
            yield nome, colunas, linhas
    finally:
        livro.close()


def levantar_subvencoes(entradas: dict, inventario: list[dict], referencia: date,
                        depara: dict | None = None) -> dict:
    """Lê registros relevantes sem carregar os livros inteiros em memória."""
    if not entradas.get("ECF"):
        raise ValueError("Informe a ECF convertida pelo Sysconv para o pré-diagnóstico de subvenções.")
    depara = depara or {}
    hashes = {item["tipo"]: item["sha256"] for item in inventario}
    evidencias = []
    cobertura = Counter()
    faltantes = []
    contagem = Counter()
    contas = defaultdict(set)
    contas_por_ano = {}
    movimentos_contabeis = []
    arquivos_lidos = [
        {"tipo": item["tipo"], "arquivo": item["arquivo"], "sha256": item["sha256"],
         "abas_relevantes": []}
        for item in inventario
    ]
    ecf_regimes = defaultdict(set)
    ecf_exclusoes = defaultdict(float)

    def adicionar(tipo, registro, aba, numero, linha, cols, *, codigo="", descricao="", valor=None,
                 natureza="", estado="Indício documental", motivo="", data_fim=None):
        competencia, ano = _periodo(_celula(linha, cols, "Mês", "Mes"),
                                    _celula(linha, cols, "Ano"), data_fim)
        cnpj = re.sub(r"\D", "", _texto(_celula(linha, cols, "CNPJ")))
        if not competencia or len(cnpj) != 14:
            contagem["identificacao_incompleta"] += 1
            return
        prazo = classificar_competencia(competencia, referencia)
        contagem[f"prazo_{prazo}"] += 1
        if prazo != "dentro":
            return
        evidencias.append(dict(zip(COLUNAS, (
            tipo, registro, entradas[tipo][1], hashes[tipo], aba, numero, cnpj,
            competencia, ano, _texto(codigo), _texto(descricao), valor, natureza,
            estado, motivo,
        ))))
        cobertura[(tipo, registro)] += 1

    roteiros = {
        "ECF": ("0010", "M300", "M350"),
        "ECD": ("I050", "I155", "I355"),
        "EFD ICMS/IPI": ("E111", "E115", "C197", "G110", "G125"),
        "EFD-Contribuições": ("0110", "F100", "M210", "M610"),
    }
    for tipo, prefixos in roteiros.items():
        entrada = entradas.get(tipo)
        if not entrada:
            faltantes.append(f"{tipo}: arquivo não fornecido")
            continue
        presentes = set()
        for aba, cols, linhas in _iterar_abas(entrada, prefixos):
            registro = next(p for p in prefixos if aba.casefold().startswith(p.casefold()))
            presentes.add(registro)
            for arquivo_lido in arquivos_lidos:
                if arquivo_lido["tipo"] == tipo:
                    arquivo_lido["abas_relevantes"].append(aba)
                    break
            for numero, linha in enumerate(linhas, 2):
                if not any(_texto(v) for v in linha):
                    continue
                if registro == "0010":
                    forma = _texto(_celula(linha, cols, "FORMA_TRIB"))
                    deslocamento = int(forma not in "123456789" and
                                      _texto(_celula(linha, cols, "FORMA_APUR")) in "123456789")
                    forma = _texto(_celula(linha, cols, "FORMA_TRIB", deslocamento=deslocamento))
                    apuracao = _texto(_celula(linha, cols, "FORMA_APUR", deslocamento=deslocamento))
                    periodos = _texto(_celula(linha, cols, "FORMA_TRIB_PER", deslocamento=deslocamento))
                    adicionar(tipo, registro, aba, numero, linha, cols, codigo=forma,
                             descricao=f"FORMA_APUR={apuracao}; FORMA_TRIB_PER={periodos}",
                             natureza="Regime ECF", estado="Contexto tributário",
                             motivo="Regime geral; conferir forma de tributação em cada período misto")
                    ecf_regimes[(_texto(_celula(linha, cols, "CNPJ")), _texto(_celula(linha, cols, "Ano")))].add(forma)
                elif registro in ("M300", "M350"):
                    tipo_lanc = _normalizar(_celula(linha, cols, "TIPO_LANCAMENTO"))
                    descricao = _texto(_celula(linha, cols, "DESCRICAO"))
                    historico = _texto(_celula(linha, cols, "HIST_LAN_LAL"))
                    valor = _numero(_celula(linha, cols, "VALOR"))
                    if not (PADRAO.search(descricao + " " + historico) or
                            (tipo_lanc.startswith("E") and valor is not None and valor > 0)):
                        continue
                    data_fim = _celula(linha, cols, "DT_FIN(M030)")
                    referencia_sem_valor = not valor or valor <= 0
                    adicionar(tipo, registro, aba, numero, linha, cols,
                             codigo=_celula(linha, cols, "CODIGO"),
                             descricao=(descricao + " | " + historico).strip(" |"), valor=valor,
                             natureza=f"Lançamento ECF {tipo_lanc or '?'}",
                             estado=("Referência sem valor" if referencia_sem_valor else
                                     "Indício para revisão" if PADRAO.search(descricao + " " + historico)
                                     else "Exclusão genérica"),
                             motivo=("Código/descrição com valor zero; não comprova exclusão" if referencia_sem_valor
                                     else "Conferir natureza e vínculo com o incentivo; M300 e M350 não são somados"),
                             data_fim=data_fim)
                    if tipo_lanc.startswith("E") and PADRAO.search(descricao + " " + historico) and valor:
                        periodo, _ = _periodo(None, None, data_fim)
                        ecf_exclusoes[(registro, _texto(_celula(linha, cols, "CNPJ")), periodo)] += valor
                elif registro == "I050":
                    descricao = _texto(_celula(linha, cols, "CTA"))
                    if PADRAO_CONTA.search(descricao):
                        codigo = _texto(_celula(linha, cols, "COD_CTA"))
                        cnpj = _texto(_celula(linha, cols, "CNPJ"))
                        ano_contabil = _texto(_celula(linha, cols, "Ano")).removesuffix(".0")
                        contas[cnpj].add(codigo)
                        contas_por_ano[(cnpj, ano_contabil, codigo)] = descricao
                        adicionar(tipo, registro, aba, numero, linha, cols, codigo=codigo,
                                 descricao=descricao, natureza="Conta contábil candidata",
                                 motivo="Nome da conta sugere tema de investimento; vínculo com ajuste fiscal pendente")
                elif registro in ("I155", "I355"):
                    codigo = _texto(_celula(linha, cols, "COD_CTAC", "COD_CTA"))
                    cnpj = _texto(_celula(linha, cols, "CNPJ"))
                    ano_contabil = _texto(_celula(linha, cols, "Ano")).removesuffix(".0")
                    descricao_conta = contas_por_ano.get((cnpj, ano_contabil, codigo))
                    if not descricao_conta:
                        continue
                    data_contabil = _celula(linha, cols, "DT_FIN(I150)", "DT_RES(I350)", "DT_FIN(I350)")
                    valor = _numero(_celula(linha, cols, "VL_SLD_FIN", "VL_CTA", "VL_CTA_FIN"))
                    adicionar(tipo, registro, aba, numero, linha, cols, codigo=codigo,
                             descricao=descricao_conta, valor=valor,
                             natureza="Movimento e saldo de conta candidata" if registro == "I155" else "Resultado de conta candidata",
                             estado="Conta para conferência", motivo="Conta candidata; saldo e movimento não equivalem ao benefício fiscal",
                             data_fim=data_contabil)
                    if registro == "I155":
                        competencia, _ = _periodo(None, None, data_contabil)
                        if (competencia and len(re.sub(r"\D", "", cnpj)) == 14
                                and classificar_competencia(competencia, referencia) == "dentro"):
                            movimentos_contabeis.append({
                                "cnpj": cnpj, "competencia": competencia, "conta": codigo,
                                "descricao": descricao_conta,
                                "debitos": _numero(_celula(linha, cols, "VL_DEB")),
                                "creditos": _numero(_celula(linha, cols, "VL_CRED")),
                                "saldo_final": valor,
                                "natureza_saldo": _texto(_celula(linha, cols, "IND_DC_FIN")),
                                "arquivo": entrada[1], "sha256": hashes[tipo], "aba": aba, "linha": numero,
                            })
                elif registro in ("E111", "E115", "C197"):
                    codigo = _texto(_celula(linha, cols, "COD_AJ_APUR", "COD_INF_ADIC", "COD_AJ"))
                    descricao = _texto(_celula(linha, cols, "DESCR_COMPL_AJ", "DESCR_COMPL", "DESCR_COMPL_AJ"))
                    periodo, _ = _periodo(_celula(linha, cols, "Mês"), _celula(linha, cols, "Ano"),
                                          _celula(linha, cols, "DT_FIN(E100)"))
                    item = _classificar_codigo(codigo, periodo, _celula(linha, cols, "CNPJ"), depara)
                    if not item and not PADRAO.search(descricao):
                        continue
                    valor = _numero(_celula(linha, cols, "VL_AJ_APUR", "VL_INF_ADIC", "VL_ICMS"))
                    adicionar(tipo, registro, aba, numero, linha, cols, codigo=codigo,
                             descricao=descricao, valor=valor,
                             natureza=item.get("tipo", "Ajuste fiscal sem classificação") if item else "Ajuste fiscal sem classificação",
                             estado="Código no de-para" if item else "Código pendente de classificação",
                             motivo="Verificar legislação estadual, vigência e natureza; não somar E111/E115/C197",
                             data_fim=_celula(linha, cols, "DT_FIN(E100)"))
                elif registro in ("G110", "G125"):
                    adicionar(tipo, registro, aba, numero, linha, cols,
                             codigo=_celula(linha, cols, "COD_IND_BEM", "IND_PER_SAI"),
                             natureza="CIAP", estado="Contexto de investimento",
                             motivo="CIAP não comprova implantação/expansão nem vínculo com subvenção")
                elif registro == "0110":
                    adicionar(tipo, registro, aba, numero, linha, cols,
                             codigo=_celula(linha, cols, "COD_INC_TRIB"),
                             natureza="Incidência PIS/COFINS", estado="Contexto tributário",
                             motivo="Incidência não define, sozinha, tributação de subvenção")
                elif registro == "F100":
                    codigo_conta = _texto(_celula(linha, cols, "COD_CTA"))
                    cnpj = _texto(_celula(linha, cols, "CNPJ"))
                    descricao = " ".join(_texto(_celula(linha, cols, nome)) for nome in
                                         ("DESC_DOC_OPER", "DESCRICAO", "COD_CTA"))
                    if not PADRAO.search(descricao) and codigo_conta not in contas.get(cnpj, set()):
                        continue
                    adicionar(tipo, registro, aba, numero, linha, cols,
                             codigo=codigo_conta, descricao=descricao,
                             valor=_numero(_celula(linha, cols, "VL_OPER", "Valor da Operação")),
                             natureza="Documento F100", motivo="Conferir conta, CST e receita; não somar à ECD/ECF")
                elif registro in ("M210", "M610"):
                    adicionar(tipo, registro, aba, numero, linha, cols,
                             codigo=_celula(linha, cols, "COD_CONT"),
                             valor=_numero(_celula(linha, cols, "VL_BC_CONT")),
                             natureza="Base de apuração PIS/COFINS", estado="Contexto tributário",
                             motivo="Base agregada; não identifica incidência de subvenção isoladamente")
        for registro in prefixos:
            if registro not in presentes:
                faltantes.append(f"{tipo}: aba {registro} ausente")

    vistos = set()
    unicas = []
    for item in evidencias:
        chave = (item["fonte"], item["sha256"], item["aba"], item["linha"])
        if chave in vistos:
            contagem["duplicadas_descartadas"] += 1
            continue
        vistos.add(chave)
        unicas.append(item)
    grupos = defaultdict(lambda: defaultdict(list))
    for item in unicas:
        grupos[(item["cnpj"], item["ano"])][item["fonte"]].append(item)
    confronto = []
    for (cnpj, ano), fontes in sorted(grupos.items()):
        fiscal = [item for item in fontes.get("EFD ICMS/IPI", [])
                  if item["registro"] in ("E111", "E115", "C197")]
        contabil = [item for item in fontes.get("ECD", []) if item["registro"] == "I050"]
        exclusoes = [item for item in fontes.get("ECF", [])
                     if item["registro"] in ("M300", "M350") and item["estado"] == "Indício para revisão"
                     and (item["valor_escriturado"] or 0) > 0
                     and item["natureza"].endswith(" E")]
        referencias_sem_valor = sum(
            item["registro"] in ("M300", "M350") and item["estado"] == "Referência sem valor"
            for item in fontes.get("ECF", [])
        )
        movimentos_ano = [item for item in movimentos_contabeis
                          if item["cnpj"] == cnpj and item["competencia"].startswith(str(ano))]
        confronto.append({
            "cnpj": cnpj, "ano": ano, "periodo_legal": "2024 em diante" if ano >= 2024 else "Até 2023",
            "ajustes_icms": len(fiscal), "contas_sinalizadas": len(contabil),
            "exclusoes_ecf_sinalizadas": len(exclusoes),
            "referencias_ecf_sem_valor": referencias_sem_valor,
            "meses_ecd_com_movimento": len({item["competencia"] for item in movimentos_ano}),
            "documentos_f100_sinalizados": sum(item["registro"] == "F100" for item in fontes.get("EFD-Contribuições", [])),
            "estado": "Fontes com movimento; vínculo pendente" if fiscal and movimentos_ano else "Evidência parcial",
            "pendencia": "Conferir ato, habilitação, natureza e vínculo; valores não somados" if ano >= 2024
                         else "Conferir espécie do benefício, requisitos e exclusões já realizadas; valores não somados",
        })
    fiscal_mensal = defaultdict(lambda: {"valor": 0.0, "linhas": 0})
    for item in unicas:
        if item["fonte"] == "EFD ICMS/IPI" and item["registro"] == "E111":
            chave = (item["cnpj"], item["competencia"])
            fiscal_mensal[chave]["valor"] += item["valor_escriturado"] or 0
            fiscal_mensal[chave]["linhas"] += 1
    contabil_mensal = defaultdict(list)
    for item in movimentos_contabeis:
        contabil_mensal[(item["cnpj"], item["competencia"])].append(item)
    conciliacao_mensal = []
    for cnpj, competencia in sorted(set(fiscal_mensal) | set(contabil_mensal)):
        fiscal = fiscal_mensal.get((cnpj, competencia), {})
        movimentos = contabil_mensal.get((cnpj, competencia), [])
        conciliacao_mensal.append({
            "cnpj": cnpj, "competencia": competencia,
            "linhas_e111": fiscal.get("linhas", 0),
            "valor_e111": round(fiscal.get("valor", 0.0), 2) if fiscal else None,
            "contas_ecd": ", ".join(sorted({item["conta"] for item in movimentos})),
            "debitos_ecd": round(sum(item["debitos"] or 0 for item in movimentos), 2) if movimentos else None,
            "creditos_ecd": round(sum(item["creditos"] or 0 for item in movimentos), 2) if movimentos else None,
            "estado": ("Ajuste fiscal e conta candidata; vínculo pendente" if fiscal and movimentos else
                       "Ajuste fiscal sem movimento candidato" if fiscal else "Movimento contábil sem E111 identificado"),
        })
    return {
        "evidencias": unicas, "cobertura": dict(cobertura), "faltantes": faltantes,
        "qualidade": dict(contagem), "depara_codigos": len(depara),
        "arquivos_lidos": arquivos_lidos,
        "movimentos_contabeis": movimentos_contabeis,
        "conciliacao_mensal": conciliacao_mensal,
        "regimes_ecf": {f"{k[0]}/{k[1]}": sorted(v) for k, v in ecf_regimes.items()},
        "exclusoes_identificadas": len(ecf_exclusoes),
        "confronto": confronto,
    }


def gerar_relatorio_subvencoes(resultado: dict, referencia: date) -> bytes:
    if len(resultado["evidencias"]) > 1_048_575:
        raise ValueError("A memória excede o limite de linhas do Excel. Divida os arquivos por período.")
    livro = Workbook(write_only=False)
    resumo = livro.active
    resumo.title = "Resumo"
    memoria = livro.create_sheet("Memoria de evidencias")
    conferencia = livro.create_sheet("Conferencia manual")
    cruzamento = livro.create_sheet("Confronto por periodo")
    conciliacao = livro.create_sheet("Conciliação mensal")
    movimentos = livro.create_sheet("Movimentos ECD")
    cobertura = livro.create_sheet("Cobertura e pendencias")
    azul = PatternFill("solid", fgColor="183153")
    branco = Font(color="FFFFFF", bold=True)

    def cabecalho(aba, valores):
        aba.append(valores)
        for celula in aba[1]:
            celula.fill = azul
            celula.font = branco
            celula.alignment = Alignment(wrap_text=True)
        aba.freeze_panes = "A2"
        aba.auto_filter.ref = f"A1:{get_column_letter(len(valores))}1"
        for indice, nome in enumerate(valores, 1):
            aba.column_dimensions[get_column_letter(indice)].width = min(max(len(nome) + 3, 16), 52)

    resumo.append(["PRÉ-DIAGNÓSTICO DE SUBVENÇÕES · SPED"])
    resumo.append(["Data de referência", referencia.isoformat()])
    resumo.append(["Estado", "Indícios documentais; nenhum crédito calculado ou validado"])
    resumo.append(["Recorte", "Somente competências inteiramente dentro dos últimos cinco anos"])
    resumo.append(["Limite", "Ato concessivo, habilitação, natureza, exclusões prévias e recolhimentos exigem conferência"])
    resumo.append([])
    resumo.append(["Registro", "Linhas de evidência"])
    totais = Counter(item["registro"] for item in resultado["evidencias"])
    for registro, total in sorted(totais.items()):
        resumo.append([registro, total])
    resumo.append([])
    resumo.append([
        "E111 escriturado sob revisão (R$)",
        round(sum(item["valor_escriturado"] or 0 for item in resultado["evidencias"]
                  if item["registro"] == "E111" and item["fonte"] == "EFD ICMS/IPI"), 2),
    ])
    resumo.append(["Interpretação", "Ajuste fiscal informado; não é crédito recuperável calculado"])
    resumo.column_dimensions["A"].width = 34
    resumo.column_dimensions["B"].width = 100

    cabecalho(memoria, ["Fonte", "Registro", "Arquivo", "SHA-256", "Aba", "Linha", "CNPJ",
                       "Competência", "Ano", "Código", "Descrição", "Valor escriturado (R$)",
                       "Natureza", "Estado", "Motivo"])
    def seguro(valor):
        if isinstance(valor, str) and valor.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + valor
        return valor

    for item in resultado["evidencias"]:
        memoria.append([seguro(item[k]) for k in COLUNAS])
    memoria.column_dimensions["K"].width = 70
    memoria.column_dimensions["O"].width = 80

    cabecalho(conferencia, ["CNPJ", "Competência", "Fonte", "Registro", "Código", "Descrição",
                          "Valor de origem (R$)", "Situação documental", "Ato concessivo / referência",
                          "Habilitação / referência", "Vínculo contábil", "Exclusão prévia conferida?",
                          "Natureza e regime confirmados?", "Revisor", "Observações", "Aba", "Linha"])
    for item in resultado["evidencias"]:
        if item["estado"] in ("Contexto tributário", "Contexto de investimento", "Referência sem valor"):
            continue
        conferencia.append([item["cnpj"], item["competencia"], item["fonte"], item["registro"],
                            seguro(item["codigo"]), seguro(item["descricao"]), item["valor_escriturado"],
                            "Pendente", None, None, None, None, None, None, None,
                            item["aba"], item["linha"]])
    conferencia.column_dimensions["F"].width = 65
    conferencia.column_dimensions["O"].width = 65

    cabecalho(cruzamento, ["CNPJ", "Ano", "Período legal", "Ajustes ICMS",
                          "Contas candidatas", "Exclusões ECF positivas", "Referências ECF sem valor",
                          "Meses ECD com movimento", "F100 sinalizados", "Estado", "Pendência"])
    for item in resultado["confronto"]:
        cruzamento.append([item[k] for k in ("cnpj", "ano", "periodo_legal", "ajustes_icms",
                            "contas_sinalizadas", "exclusoes_ecf_sinalizadas",
                            "referencias_ecf_sem_valor", "meses_ecd_com_movimento",
                            "documentos_f100_sinalizados", "estado", "pendencia")])
    cruzamento.column_dimensions["K"].width = 85

    cabecalho(conciliacao, ["CNPJ", "Competência", "Linhas E111", "E111 escriturado (R$)",
                          "Contas candidatas ECD", "Débitos ECD (R$)", "Créditos ECD (R$)",
                          "Estado do cruzamento"])
    for item in resultado.get("conciliacao_mensal", []):
        conciliacao.append([item[k] for k in (
            "cnpj", "competencia", "linhas_e111", "valor_e111", "contas_ecd",
            "debitos_ecd", "creditos_ecd", "estado",
        )])
    conciliacao.column_dimensions["E"].width = 36
    conciliacao.column_dimensions["H"].width = 60

    cabecalho(movimentos, ["CNPJ", "Competência", "Conta", "Descrição da conta",
                        "Débitos (R$)", "Créditos (R$)", "Saldo final (R$)", "Natureza do saldo",
                        "Arquivo", "SHA-256", "Aba", "Linha", "Situação"])
    for item in resultado.get("movimentos_contabeis", []):
        movimentos.append([
            item["cnpj"], item["competencia"], seguro(item["conta"]), seguro(item["descricao"]),
            item["debitos"], item["creditos"], item["saldo_final"], item["natureza_saldo"],
            item["arquivo"], item["sha256"], item["aba"], item["linha"],
            "Conta candidata; vínculo fiscal não confirmado",
        ])
    movimentos.column_dimensions["D"].width = 65
    movimentos.column_dimensions["M"].width = 58

    cabecalho(cobertura, ["Tipo", "Detalhe", "Quantidade / estado"])
    for item in resultado.get("arquivos_lidos", []):
        cobertura.append(["Arquivo recebido", item["tipo"], item["arquivo"]])
        cobertura.append(["SHA-256 do arquivo", item["tipo"], item["sha256"]])
        cobertura.append(["Abas reconhecidas", item["tipo"], ", ".join(item["abas_relevantes"]) or "Nenhuma aba esperada"])
    for (tipo, registro), quantidade in sorted(resultado["cobertura"].items()):
        cobertura.append(["Lidas no recorte", f"{tipo} · {registro}", quantidade])
    for pendencia in resultado["faltantes"]:
        cobertura.append(["Fonte ausente", pendencia, "Conferir arquivo e conversão Sysconv"])
    for nome, total in sorted(resultado["qualidade"].items()):
        cobertura.append(["Qualidade", nome, total])
    cobertura.append(["De-para", "Códigos classificados pelo usuário", resultado["depara_codigos"]])
    cobertura.column_dimensions["B"].width = 70
    cobertura.column_dimensions["C"].width = 45
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()
