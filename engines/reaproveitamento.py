"""Localiza edições concluídas no Parquet anterior sem carregar todos os textos."""

import pyarrow.parquet as pq

CHAVE = ("url_documento_original", "numero_edicao", "data_publicacao", "tipo")


class EdicoesAnteriores:
    def __init__(self, dados, observabilidade):
        self.indice = {}
        self.metricas = {}
        self.urls_listadas = {}
        self.arquivo = None
        if not dados.is_file() or not observabilidade.is_file():
            return
        self.metricas = {
            (linha["url_documento_original"], linha["numero_edicao"]): linha
            for linha in pq.read_table(observabilidade).to_pylist()
            if linha["status_extracao"] == "SUCCESS" and linha["hash_documento"]
        }
        self.urls_listadas = {
            (linha.get("url_listada") or url, numero): url
            for (url, numero), linha in self.metricas.items()
        }
        self.arquivo = pq.ParquetFile(dados)
        # Indexa só as colunas de identificação e lê o texto quando há reaproveitamento.
        for grupo in range(self.arquivo.num_row_groups):
            chaves = self.arquivo.read_row_group(grupo, columns=list(CHAVE))
            for indice, linha in enumerate(chaves.to_pylist()):
                chave = tuple(linha[campo] for campo in CHAVE)
                if chave in self.indice:
                    self.indice[chave] = None
                else:
                    self.indice[chave] = (grupo, indice)

    def buscar(self, url, numero, data, tipo):
        posicao = self.indice.get((url, numero, data, tipo))
        metricas = self.metricas.get((url, numero))
        if posicao is None or metricas is None:
            return None
        grupo, indice = posicao
        tabela = self.arquivo.read_row_group(grupo).slice(indice, 1)
        texto = tabela["texto_completo"][0].as_py()
        if not texto or len(texto.strip()) != metricas["quantidade_caracteres"]:
            return None
        return tabela, metricas

    def buscar_listada(self, url, numero, data, tipo):
        original = self.urls_listadas.get((url, numero), url)
        return self.buscar(original, numero, data, tipo)
