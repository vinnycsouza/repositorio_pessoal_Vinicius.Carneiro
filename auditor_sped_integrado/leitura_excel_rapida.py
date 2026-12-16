"""Leitura contínua de linhas XLSX sem construir objetos Cell para cada campo.

Mantém a ordem e as posições das colunas do Excel do Sysconv, inclusive células
ausentes. O leitor convencional continua disponível para abas fora dos fluxos
C170/C190. Valores especiais desconhecidos geram erro em vez de serem omitidos.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
from typing import Callable
from xml.etree import ElementTree as ET
from zipfile import ZipFile


NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_COLUNA = re.compile(r"([A-Z]+)")
_INTEIRO = re.compile(r"^[+-]?\d+$")


def _indice_coluna(referencia: str) -> int:
    letras = _COLUNA.match(referencia)
    if letras is None:
        raise ValueError(f"Referência de célula inválida: {referencia!r}")
    indice = 0
    for letra in letras.group(1):
        indice = indice * 26 + ord(letra) - ord("A") + 1
    return indice - 1


def _valor(celula: ET.Element, compartilhadas) -> object:
    tipo = celula.get("t", "n")
    if tipo == "inlineStr":
        interno = celula.find(NS + "is")
        return "" if interno is None else "".join(
            parte.text or "" for parte in interno.iter(NS + "t")
        )
    bruto = celula.findtext(NS + "v")
    if bruto is None:
        return None
    if tipo == "s":
        return compartilhadas[int(bruto)]
    if tipo == "b":
        return bruto == "1"
    if tipo in ("str", "e", "d"):
        return bruto
    if tipo == "n":
        return int(bruto) if _INTEIRO.fullmatch(bruto) else float(bruto)
    raise ValueError(f"Tipo de célula XLSX não suportado: {tipo!r}")


def iterar_linhas(arquivo: str | Path | bytes, livro, nome_aba: str,
                 selecionar_colunas: Callable[[tuple], set[int]] | None = None):
    """Entrega tuplas como ``iter_rows(values_only=True)`` em modo contínuo.

    O caminho da aba e as strings compartilhadas vêm do livro aberto pelo
    openpyxl; o XML de cada aba é analisado uma vez e liberado linha a linha.
    """
    fonte = BytesIO(arquivo) if isinstance(arquivo, bytes) else Path(arquivo)
    caminho = livro[nome_aba]._worksheet_path.lstrip("/")
    compartilhadas = livro[nome_aba]._shared_strings
    with ZipFile(fonte) as pacote, pacote.open(caminho) as xml:
        eventos = ET.iterparse(xml, events=("start", "end"))
        planilha = None
        indice_esperado = 1
        indices_necessarios = None
        largura_cabecalho = 0
        for evento, elemento in eventos:
            if evento == "start" and elemento.tag == NS + "sheetData":
                planilha = elemento
            elif evento == "end" and elemento.tag == NS + "row":
                numero = int(elemento.get("r", indice_esperado))
                if numero < indice_esperado:
                    raise ValueError(f"Linhas fora de ordem em {nome_aba}: {numero}")
                for _ in range(indice_esperado, numero):
                    yield (None,) * largura_cabecalho
                valores = {}
                maior = -1
                for celula in elemento.iter(NS + "c"):
                    indice = _indice_coluna(celula.get("r", ""))
                    maior = max(maior, indice)
                    if indices_necessarios is None or indice in indices_necessarios:
                        valores[indice] = _valor(celula, compartilhadas)
                linha = [None] * max(maior + 1, largura_cabecalho)
                for indice, valor in valores.items():
                    linha[indice] = valor
                tupla = tuple(linha) if linha else []
                if numero == 1:
                    largura_cabecalho = len(tupla)
                    if selecionar_colunas is not None:
                        indices_necessarios = set(selecionar_colunas(tupla))
                yield tupla
                indice_esperado = numero + 1
                elemento.clear()
                if planilha is not None:
                    planilha.clear()
