Desafio técnico: coleta de diário oficial municipal
===================================================

Contexto
--------

Você vai coletar os diários oficiais municipais dos últimos 60 dias nas fontes listadas na seção "O desafio", estruturar os dados e **provar** que a coleta está completa.

Na Sigalei, monitoramos mais de 1.200 diários municipais, e cada um publica de um jeito diferente. No dia a dia, quem escreve boa parte dos coletores são agentes de IA. O nosso trabalho é dizer a eles o que fazer, revisar o que produzem e verificar se o resultado está certo. Este desafio simula exatamente isso.

O que mais nos interessa não é o volume de código. É como você sabe que a coleta está certa e como explica as decisões que tomou.

O desafio
---------

Colete todas as edições publicadas nos **últimos 60 dias**, contados a partir da data em que você rodar a coleta, nas duas fontes abaixo. Informe no README o intervalo exato coletado (data inicial e final).

| Fonte | URL |
| --- | --- |
| Diário Oficial de Macapá (AP) | [macapa.ap.gov.br/diarios-oficiais](https://macapa.ap.gov.br/diarios-oficiais/) |
| Diário Oficial de Fortaleza (CE) | [diariooficial.fortaleza.ce.gov.br](https://diariooficial.fortaleza.ce.gov.br/) |

Para cada edição, queremos:

*   Data de publicação e número da edição
*   Tipo: normal, extra ou suplemento. Se a fonte usar outra nomenclatura, mapeie para esses três tipos e explique o mapeamento no README.
*   URL do documento original (PDF ou página)
*   Texto completo extraído do documento
*   Data e hora da coleta, com fuso horário (ISO 8601)

O texto extraído deve estar completo e legível, pronto para ser indexado e pesquisado. Não basta guardar o link do PDF.

O formato de saída é escolha sua: JSONL, CSV, Parquet ou SQLite. Diga no README por que escolheu.

Entregáveis
-----------

Envie um repositório Git (GitHub) contendo:

1.  **Coletor** em Python que receba um intervalo de datas e reproduza a coleta.
2.  **Dados coletados** no formato que você escolheu. Os PDFs não precisam ir para o repositório.
3.  **Script de verificação** que rode sobre os dados e responda: a coleta está completa? Há duplicatas? Algum texto saiu vazio ou ilegível? O script deve terminar com erro quando encontrar problema.
4.  **README** de até uma página (cerca de 600 palavras) com:
    *   Como rodar o coletor e a verificação
    *   Como cada fonte funciona e o que você descobriu sobre ela
    *   **Como você sabe que não faltou nenhuma edição**
    *   O que ficou de fora e o que você faria com mais tempo
    *   O que quebraria primeiro se a fonte mudasse
    *   Qual é a parte mais frágil do seu código e por quê
    *   Como usou IA: o que ela gerou e o que você mudou ou cortou

Regras
------

*   **Prazo:** até 29/11/2026, às 23h59 (horário de Brasília). Envie o link do repositório para `danilo@sigalei.com.br`.
*   **IA é permitida e incentivada.** É assim que trabalhamos. Mas você responde por cada linha: na conversa seguinte, vamos pedir que explique e modifique o código ao vivo, sem IA.
*   **Simplicidade conta.** Prefira a solução mais simples que funcione. Abstrações, classes e dependências que não se pagam contam contra.
*   **Se a fonte bloquear, cair ou estiver incompleta**, não tente burlar proteções. Registre o que aconteceu, como diagnosticou e o que faria. Um relatório bem fundamentado do problema é uma entrega válida.
*   **Seja gentil com a fonte:** intervalo entre requisições e nada de paralelismo agressivo.
*   **Dúvidas:** escreva para `danilo@sigalei.com.br`. Se não tiver resposta a tempo, decida, registre a decisão no README e siga.

Como vamos avaliar
------------------

| Critério | O que olhamos |
| --- | --- |
| Completude e correção | Edições encontradas, extras e suplementos incluídos, datas certas, sem duplicatas |
| Verificação | Se o script pegaria os problemas que importam, inclusive os da sua própria coleta |
| Investigação da fonte | O quanto você entendeu como a fonte funciona e onde ela pode falhar |
| Simplicidade | Código fácil de ler e de mudar, sem complexidade sobrando |
| Comunicação | README claro, decisões justificadas, limites admitidos |

**Próximo passo:** Caso o desafio seja aprovado, vamos ter uma conversa de cerca de 1 hora. Nela, você apresenta a solução, responde perguntas sobre as decisões e faz uma pequena mudança no código ao vivo. Depois, resolvemos juntos um caso de diagnóstico de coleta.