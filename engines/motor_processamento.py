"""Esquema e processamento de documentos dos diários oficiais."""

import csv
import json
import logging
import re
import subprocess
import time
import unicodedata
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

import pyarrow as pa

LOG = logging.getLogger(__name__)

ESQUEMA = pa.schema([
    ("data_publicacao", pa.date32()),
    ("numero_edicao", pa.string()),
    ("tipo", pa.string()),
    ("url_documento_original", pa.string()),
    ("tipo_URL", pa.string()),
    ("texto_completo", pa.string()),
    ("data_coleta", pa.string()),
])


def classificar_edicao(titulo, url, tipo_fonte=""):
    """Mapeia os marcadores do catálogo e do nome do documento."""
    nome_arquivo = urlsplit(url).path.rsplit("/", 1)[-1]
    for rotulo in (tipo_fonte, titulo, unquote(nome_arquivo)):
        palavras = set(re.findall(r"[a-z]+", str(rotulo).casefold()))
        if "suplemento" in palavras:
            return "suplemento"
        if "extra" in palavras:
            return "extra"
        if "normal" in palavras or "ordinaria" in palavras or "ordinária" in str(rotulo).casefold():
            return "normal"
    return "normal"


def legivel(texto):
    caracteres = [letra for letra in texto if not letra.isspace()]
    return bool(caracteres) and any(letra.isalpha() for letra in caracteres) and (
        sum(letra == "\ufffd" or unicodedata.category(letra) == "Co" for letra in caracteres)
        / len(caracteres) < 0.02
    )


def executar(*comando, entrada=None):
    return subprocess.run(
        comando, input=entrada, check=True, capture_output=True, timeout=120
    ).stdout


def registrar_metricas(conteudo, texto, total, nativas, tentativas_ocr, palavras, erros, revisar, render, ocr):
    if nativas == total:
        metodo = "html" if total == 0 else "nativo"
    else:
        metodo = "hibrido" if nativas else "ocr"
    status = "PARTIAL_SUCCESS" if erros and texto else "FAILED" if erros else "SUCCESS"
    metricas = {
        "hash_documento": sha256(conteudo).hexdigest(),
        "quantidade_paginas": total or None,
        "quantidade_caracteres": len(texto),
        "metodo_extracao": metodo,
        "confianca_ocr": round(sum(palavras) / len(palavras), 2) if palavras else None,
        "paginas_com_erro": erros,
        "paginas_para_revisao": revisar,
        "status_extracao": status,
        "requer_reprocessamento": bool(erros or revisar),
        "paginas_ocr": tentativas_ocr,
        "tempo_renderizacao_s": round(render, 3),
        "tempo_ocr_s": round(ocr, 3),
    }
    LOG.info("Métricas de extração | %s", json.dumps(metricas, ensure_ascii=False))
    return metricas


def girar_pgm(imagem, graus):
    formato, dimensoes, nivel, pixels = imagem.split(b"\n", 3)
    largura, altura = map(int, dimensoes.split())
    if formato != b"P5" or nivel != b"255" or len(pixels) != largura * altura:
        raise ValueError("Imagem PGM inválida para rotação.")
    if graus == 180:
        return imagem[:-len(pixels)] + pixels[::-1]

    girada = bytearray(len(pixels))
    for y in range(altura):
        linha = pixels[y * largura:(y + 1) * largura]
        if graus == 90:
            girada[altura - y - 1::altura] = linha
        else:
            girada[y::altura] = linha[::-1]
    return f"P5\n{altura} {largura}\n255\n".encode() + girada


def ler_ocr(imagem, pasta, modo):
    saida = Path(pasta) / "pagina"
    executar(
        "tesseract", "stdin", str(saida), "-l", "por", "--dpi", "300",
        "--psm", str(modo), "txt", "tsv", entrada=imagem,
    )
    texto = saida.with_suffix(".txt").read_text(encoding="utf-8")
    with saida.with_suffix(".tsv").open(encoding="utf-8", newline="") as arquivo:
        palavras = [
            (linha["text"], float(linha["conf"]))
            for linha in csv.DictReader(arquivo, delimiter="\t", quoting=csv.QUOTE_NONE)
            if linha["level"] == "5" and linha["text"] and float(linha["conf"]) >= 0
        ]
    return texto, palavras


def pontuar_orientacao(palavras):
    pontos = 0.0
    for palavra, confianca in palavras:
        letras = "".join(letra for letra in palavra.upper() if letra.isalpha())
        pistas = set(letras) & set("AREM")
        if len(letras) >= 3 and pistas & {"A", "E"} and pistas & {"R", "M"}:
            pontos += max(confianca - 60, 0) * len(pistas)
    return pontos


def ocr_pagina(imagem, pasta):
    texto, palavras = ler_ocr(imagem, pasta, modo=1)
    media = sum(conf for _, conf in palavras) / len(palavras) if palavras else 0
    if media >= 75 and pontuar_orientacao(palavras) > 0 and legivel(texto):
        return texto, [conf for _, conf in palavras]

    # Só testa as rotações adicionais quando a primeira leitura é insatisfatória.
    melhor = pontuar_orientacao(palavras)
    angulo = 0
    pontuacoes = {0: round(melhor, 1)}
    for graus in (90, 180, 270):
        candidato, reconhecidas = ler_ocr(girar_pgm(imagem, graus), pasta, modo=3)
        pontos = pontuar_orientacao(reconhecidas)
        pontuacoes[graus] = round(pontos, 1)
        if pontos > melhor and legivel(candidato):
            texto, palavras, melhor, angulo = candidato, reconhecidas, pontos, graus
    LOG.info("Orientação OCR | rotação horária adicional: %d° | pontuação A/R/E/M: %s",
             angulo, pontuacoes)
    confiancas = [conf for _, conf in palavras]
    return texto, confiancas


def extrair_pdf(conteudo, observar=None):
    texto = executar("pdftotext", "-enc", "UTF-8", "-", "-", entrada=conteudo).decode()
    # O separador do Poppler permite decidir por página se o OCR é necessário.
    paginas = texto.removesuffix("\f").split("\f")
    nativas = tentativas_ocr = 0
    erros = {}
    revisar = []
    palavras = []
    tempo_render = tempo_ocr = 0.0

    with TemporaryDirectory() as pasta:
        for indice, pagina in enumerate(paginas, start=1):
            if legivel(pagina):
                nativas += 1
                continue
            tentativas_ocr += 1
            paginas[indice - 1] = ""
            LOG.info("OCR na página %d/%d", indice, len(paginas))
            try:
                inicio = time.perf_counter()
                imagem = executar(
                    "pdftoppm", "-r", "300", "-f", str(indice), "-l", str(indice),
                    "-singlefile", "-gray", "-", entrada=conteudo,
                )
                render = time.perf_counter() - inicio
                tempo_render += render
                inicio = time.perf_counter()
                extraido, confiancas = ocr_pagina(imagem, pasta)
                duracao = time.perf_counter() - inicio
                tempo_ocr += duracao
                if not legivel(extraido):
                    raise ValueError("Texto sem conteúdo aproveitável após OCR.")
                media = sum(confiancas) / len(confiancas) if confiancas else None
                if media is None or media < 75:
                    revisar.append(indice)
                palavras.extend(confiancas)
                paginas[indice - 1] = extraido
                LOG.info(
                    "Página %d/%d | render %.2f s | OCR %.2f s | %d caracteres | confiança %s",
                    indice, len(paginas), render, duracao, len(extraido),
                    f"{media:.1f}" if media is not None else "indisponível",
                )
            except FileNotFoundError as erro:
                erros[indice] = f"Executável ou saída ausente: {erro.filename}."
                paginas[indice:] = [""] * (len(paginas) - indice)
                break
            except subprocess.CalledProcessError as erro:
                detalhe = erro.stderr.decode(errors="replace").strip()
                erros[indice] = f"{erro.cmd[0]} falhou. {detalhe}"
            except (OSError, subprocess.TimeoutExpired, ValueError) as erro:
                erros[indice] = str(erro)
            if indice in erros:
                LOG.warning("Falha na página %d: %s", indice, erros[indice])

    texto = "\n\n".join(pagina.strip() for pagina in paginas)
    metricas = registrar_metricas(
        conteudo, texto.strip(), len(paginas), nativas, tentativas_ocr, palavras,
        list(erros), revisar, tempo_render, tempo_ocr,
    )
    if observar is not None:
        observar(metricas)
    if erros:
        detalhes = "; ".join(f"página {numero}: {erro}" for numero, erro in erros.items())
        raise ValueError(f"Extração incompleta ({detalhes}).")
    return texto
