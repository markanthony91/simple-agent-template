# Validação das jornadas de web e WhatsApp

O objetivo é que pelo menos 95% dos turnos de cada canal recebam a primeira informação útil em até três segundos. No chat, o relógio começa no envio do formulário e termina ao exibir o conteúdo esperado no navegador. No WhatsApp do laboratório, começa antes do POST de entrada e termina ao receber o HTTP 200 do webhook do Canais para o primeiro recibo de entrega de uma parte com o conteúdo esperado. A diferença usa o mesmo relógio monotônico do gerador antes do envio e depois do retorno. Ao final do ensaio, uma conferência independente no banco exige que o Gateway tenha associado todos os recibos às partes enviadas. A latência dessa conferência não entra na espera da pessoa. Uma resposta ausente conta como falha no total previsto.

## Escopo do laboratório

- Duas carteiras sintéticas compartilham duas réplicas de Runtime com quatro executores cada. O Gateway roda com quatro slots. PostgreSQL e Redis são locais e descartáveis. O Canais tem um banco próprio.
- O navegador Chromium usa a aplicação de Playground compilada e o fluxo de streaming. O diretório de carteiras é uma fixture local. O Canais recebe webhooks HTTP assinados. A autenticação, persistência dos recibos, encaminhamento privado, roteamento, fila, execução do grafo e ferramentas são exercitados pelo código dos serviços.
- Cada conversa tem quatro turnos em ordem. A saudação exige uma chamada ao modelo. A FAQ exige ler a página OKF do respectivo escopo e responder o dia correto. O turno seguinte confirma a identidade sintética. A confirmação de PIX lê a política, gera um acordo simulado e exibe o resumo. Não há chamadas financeiras externas.
- O modelo usa streaming roteirizado com atraso definido por inferência. O transporte da Meta é local, com 30 ms até o aceite e 120 ms adicionais até o callback sintético. A duração entre o aceite e a entrega em um telefone real é medida separadamente.
- O gerador distribui os inícios das conversas durante o intervalo solicitado. Uma população de 1.000 pessoas nesse intervalo tem um perfil de carga diferente de 1.000 mensagens no mesmo instante. As duas réplicas do Runtime iniciam aquecidas.

## Resultado das mil jornadas

A entrada de 1.000 participantes foi distribuída por uma hora. Cada participante prosseguiu após a informação útil do turno anterior. O modelo demorou um segundo por inferência. A campanha e a conferência de recibos terminaram em 1 h e 12 s.

| Canal | Turnos previstos | Respostas válidas | Em até 3 s | % dos previstos | p95 das respostas | Meta de 95% |
|---|---:|---:|---:|---:|---:|---|
| Chat no navegador | 400 | 360 | 338 | 84,50% | 7,203 s | Abaixo da meta |
| WhatsApp simulado | 3600 | 3600 | 3552 | 98,67% | 2,830 s | Atingida |

O Canais registrou 3600 de 3600 recibos de entrega simulados e o Gateway associou 3600 às respectivas partes. O Runtime terminou 7595 execuções com sucesso. O banco registrou 995 acordos simulados em 995 sessões distintas. A amostragem observou até 1 mensagem pendente no Gateway e 2 na fila do Runtime.

| Turno | Web p95 | WhatsApp simulado p95 |
|---|---:|---:|
| Saudação | 1,256 s | 1,827 s |
| Consulta de conhecimento | 2,277 s | 2,837 s |
| Identificação | 6,143 s | 2,835 s |
| Confirmação de acordo PIX | 11,152 s | 2,857 s |

Houve 35 timeouts de tela, 5 na identificação e 30 no PIX. Cinco jornadas encerraram antes de solicitar o acordo, o que explica os 995 acordos. O Runtime processou os 395 turnos efetivamente iniciados na web e incluiu o resumo nos 95 resultados que o solicitaram. O navegador confirmou 65 desses resumos no prazo máximo de observação de 30 segundos. No WhatsApp, os 3.600 turnos foram entregues e reconciliados. Nenhuma execução ficou em fila no encerramento. Os detalhes agregados por turno e por janela, as filas finais e as contagens verificadas estão no [relatório em JSON](jornadas-canais-2026-11-28.json).

Como referência para uma chegada concentrada, um ensaio anterior com 1.000 pedidos de uma só vez, quatro réplicas locais de 40 executores e modelo simulado de quatro segundos obteve 43,170 s de p95 até o primeiro texto. Essa configuração era experimental. [Resultado da rajada isolada](aurora-runtime-capacity.md#rajada-isolada)

## Diagnóstico de exibição no Playground

Em seguida, 16 novas jornadas usaram o mesmo modelo sintético e duas carteiras, com oito jornadas por configuração de `hideToolCalls`. Com os detalhes de ferramentas à mostra, 28 de 32 turnos exibiram o conteúdo em até 3 s. Cinco de oito resumos PIX cumpriram esse prazo. Um resumo ainda estava ausente do DOM ao fim de 30 s. Com os detalhes ocultos, todos os 32 turnos cumpriram o prazo, incluindo os oito resumos. A amostra indica onde investigar o streaming e a renderização. Para confirmar o efeito em carga, o próximo teste deve repetir a hora com a correção no Playground e o mesmo perfil de tráfego.

## Reteste com as correções publicadas

O ensaio repetiu as 1.000 jornadas, com a mesma distribuição em uma hora, 900 conversas de WhatsApp e 100 de Playground. Ambas as réplicas começaram aquecidas, com quatro executores cada. Cada inferência simulada levou um segundo. No Playground, os detalhes das ferramentas ficaram abertos. A correção da rolagem e a ordenação dos checkpoints foram exercitadas juntas. [Correção do Playground](https://github.com/markanthony91/zerai-portfolio-playground/pull/33) · [Correção do Runtime](https://github.com/markanthony91/simple-agent-template/pull/106)

| Canal | Respostas válidas / previstas | Em até 3 s | p95 das respostas válidas |
|---|---:|---:|---:|
| Playground no Chromium | 400/400 | 400 (100,00%) | 2,294 s |
| WhatsApp com Meta simulada | 3600/3600 | 3550 (98,61%) | 2,829 s |

O banco confirmou 100/100 resumos PIX web. O navegador encontrou 100 resumos completos após a recarga. O Gateway conciliou 3600/3600 recibos. O Runtime gravou 1000 acordos sintéticos em 1000 sessões distintas. Na amostragem, pelo menos 682 checkpoints filhos receberam um UUID menor que o do pai. A consulta de histórico usa a ordem de gravação no PostgreSQL. [Contagens, filas e percentis por turno](jornadas-canais-reteste-2026-11-28.json)

O Playground 0.11.1 e o Runtime 0.21.1 foram publicados no Railway. A ordenação do Runtime usada na hora tem a mesma árvore sintática Python da publicada. A imagem publicada verifica também a presença da coluna de compatibilidade histórica ao iniciar o executor sob demanda. Um teste separado partiu do serviço de Playground hospedado e fez duas perguntas com Gemini na mesma conversa do escopo 7. O prazo vigente e o horário do chat foram respondidos em 2,820 s e 1,810 s até a resposta completa. O estado e as consultas de histórico com limites de 1 e 10 devolveram a mesma resposta e o mesmo checkpoint. O ensaio do navegador usou Chromium local. A sessão hospedada de operador disponível para o teste exigiu um novo login.

## Verificações publicadas

A recuperação do Gateway 0.9.0 passou por cinco interrupções com PostgreSQL 17. A suíte exercitou a queda depois da submissão ao provedor e antes da gravação do aceite. O recibo correspondente desbloqueou a continuidade sem duplicar o envio. O Runtime fornece uma execução persistente por chave nas chamadas de espera pela mesma conversa. O Canais 0.95.0 persiste recibos antes do encaminhamento e conserva separadamente aceite, entrega e leitura. [Gateway](https://github.com/markanthony91/zerai-conversation-gateway/pull/14) · [Runtime](https://github.com/markanthony91/simple-agent-template/pull/99) · [Canais](https://github.com/markanthony91/zerai-channel-console/pull/246)

No teste real do FastCollect, uma sessão gerou um disparo com um identificador de mensagem. O aceite ocorreu 1,742 s depois do registro no Canais. O callback assinado de entrega chegou 19,035 s após esse registro e 24,620 s após o POST do portal. O callback de envio chegou depois da confirmação de entrega. A Meta marcou a leitura do mesmo identificador às 14h56min22s de Brasília. O Canais recebeu esse recibo às 14h56min22,637s. [Registro do teste real](https://trello.com/c/XWjDuPRl#comment-6b0b124577f4915fc27f52d2). Esta amostra mede um template de saída. A parte interativa do WhatsApp real requer amostras de turnos recebidos e respondidos pelo agente.

As três perguntas da Aurora chegaram pelo serviço de Playground ao Runtime publicado e ao Gemini. O primeiro fato correto apareceu no stream em 2,051 s para o prazo vigente, 1,323 s para o atendimento e 1,551 s para o prazo histórico. A leitura da página correta e uma chamada de modelo por pergunta foram verificadas em separado no mesmo artefato. A habilitação abrange somente o escopo 7. [Medições e fontes da Aurora](faq-publica-aurora.md)

## Resposta interativa do WhatsApp real

Em 28/11, o operador respondeu ao template já entregue do FastCollect, escopo 5, perguntando pelo horário de atendimento. Às 17h16min27,772s de Brasília, o Canais recebeu a entrada. A Meta marcou a entrega da primeira parte da resposta às 17h16min50s. O intervalo do webhook de entrada até a chegada do recibo de entrega ao Canais foi de **22,670 s**.

| Etapa observada | Segundos |
|---|---:|
| Entrada no Canais até a gravação no Gateway | 0,031 |
| Gateway até a admissão no Runtime, com a preparação da sessão | 0,384 |
| Fila do Runtime | 0,052 |
| Execução do agente | 18,785 |
| Fim da execução até o aceite da primeira parte pela Meta | 1,137 |
| Aceite da primeira parte até o recibo de entrega no Canais | 2,280 |

O vínculo do escopo, o ID idempotente do turno e o recibo da primeira parte identificaram a mesma conversa nos bancos dos serviços. As dez passagens pelo nó do modelo somaram aproximadamente 15,261 s pelos intervalos entre checkpoints no processo hospedado. Esse número inclui o trabalho local do nó. Houve nove chamadas de conhecimento (duas de índice, duas de busca, uma leitura de seção, três leituras de página e uma listagem) e uma consulta ao relógio. Uma única conversa mede o percurso naquele horário. [Recurso de FAQ da Aurora](faq-publica-aurora.md)

O OKF Service confirmou que a release ativa do escopo 5 correspondia ao snapshot dessa conversa. O snapshot expôs 330 arquivos para as ferramentas, 314 em `GLOBAL/` e 16 em `COMPANIES/fastpay/INSTITUTIONS/will-bank/CARTAO_DE_CREDITO/`. Nenhum dos 330 documentos menciona a marca FastCollect. A seção sobre horário em `GLOBAL/12_JURIDICO_E_RECLAMACOES/ouvidoria.md` deixa o dado a definir pela operação. As ocorrências de 24 horas nos documentos institucionais são sobre validade de pagamento. A busca na base disponível ao agente não encontrou um horário de atendimento confirmado da FastCollect.

Na resposta real, a assistente pediu nome e três dígitos do CPF e sugeriu que conseguiria consultar horários depois da identificação. Para essa pergunta pública, a resposta esperada é explicitar que o horário ainda não foi informado. A recomendação é homologar também o caso de informação ausente, com busca limitada e escopo correto. A antecipação de FAQ só resolve o caso positivo quando existe fonte aplicável publicada.

## Interpretação dos resultados

São previstos quatro turnos por participante, registrados no denominador do canal mesmo quando o participante interrompe sua jornada. A saída preserva turnos iniciados, respostas válidas, ausentes, percentual em até três segundos e p95 das respostas válidas. As janelas agrupam conclusões. Durante o ensaio, um arquivo adjacente com extensão `.partial` guarda o progresso. No reteste do PIX, o navegador também confere o valor, a forma de pagamento, o código de simulação e as instruções finais. Após encerrar cada jornada web, recarrega a mesma conversa e procura novamente o resumo completo. A recarga acontece depois da medição do primeiro conteúdo útil. O relatório informa quantos resumos permaneceram visíveis e quantos o Runtime persistiu. O código de saída 0 exige integridade e o objetivo de 95% nos dois canais. O código 1 indica falha funcional e o código 2 indica que pelo menos um canal ficou abaixo da meta de tempo.

Na primeira execução longa, havia durações negativas ao cruzar horários de parede do banco e do webhook. A execução foi interrompida e seus percentis foram descartados. O gerador passou a usar o relógio monotônico para o intervalo completo do WhatsApp. O horário UTC de cada recibo continua no registro operacional.

## Próximo experimento de latência

O Gateway prepara a sessão e aguarda o turno do agente. Cada espera verifica o resultado no PostgreSQL a cada 250 ms. Um candidato local usa a notificação de conclusão que o Runtime já publica no Redis e confirma o resultado no banco, com retorno à verificação periódica quando necessário. Em oito durações roteirizadas, a mediana entre gravar o resultado e devolvê-lo ao chamador caiu de 108,2 ms para 1,6 ms. O pico sequencial aumentou de uma para duas conexões Redis. A opção está desligada por padrão, em PR de rascunho. O custo e o ganho para o usuário precisam de um canário com a mesma carga antes de alterar a configuração hospedada. [PR do experimento](https://github.com/markanthony91/simple-agent-template/pull/103)

## Reproduzir

Requer os projetos do Gateway e Canais com dependências instaladas, o Playground previamente compilado com Chromium disponível, o Python do Runtime, PostgreSQL e Redis no PATH. O relatório é gravado em um caminho novo. Executar a partir da raiz do repositório do Runtime.

```sh
PYTHONPATH=src:. python -m scripts.benchmark_channel_journeys.lab \
  --gateway ../zerai-conversation-gateway --channels ../zerai-channel-console \
  --playground ../zerai-portfolio-playground --users 1000 --spread 3600 \
  --model-seconds 1 --output /tmp/jornadas-1000.json
```

[Ensaio anterior de 12.600 turnos no Runtime](escala-sustentada-2026-11-28.md) · [Acompanhamento no Trello](https://trello.com/c/dyRIYqAd)
