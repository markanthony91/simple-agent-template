# Validação das jornadas de web e WhatsApp

O objetivo é que pelo menos 95% dos turnos de cada canal recebam a primeira informação útil em até três segundos. No chat, o relógio começa no envio do formulário e termina ao exibir o conteúdo esperado no navegador. No WhatsApp do laboratório, começa antes do POST de entrada e termina ao receber o HTTP 200 do webhook do Canais para o primeiro recibo de entrega de uma parte com o conteúdo esperado. A diferença usa o mesmo relógio monotônico do gerador antes do envio e depois do retorno. Ao final do ensaio, uma conferência independente no banco exige que o Gateway tenha associado todos os recibos às partes enviadas. A latência dessa conferência não entra na espera da pessoa. Uma resposta ausente conta como falha no total previsto.

## Escopo do laboratório

- Duas carteiras sintéticas compartilham duas réplicas de Runtime com quatro executores cada. O Gateway roda com quatro slots. PostgreSQL e Redis são locais e descartáveis. O Canais tem um banco próprio.
- O navegador Chromium usa a aplicação de Playground compilada e o fluxo de streaming. O diretório de carteiras é uma fixture local. O Canais recebe webhooks HTTP assinados. A autenticação, persistência dos recibos, encaminhamento privado, roteamento, fila, execução do grafo e ferramentas são exercitados pelo código dos serviços.
- Cada conversa tem quatro turnos em ordem. A saudação exige uma chamada ao modelo. A FAQ exige ler a página OKF do respectivo escopo e responder o dia correto. O turno seguinte confirma a identidade sintética. A confirmação de PIX lê a política, gera um acordo simulado e exibe o resumo. Não há chamadas financeiras externas.
- O modelo usa streaming roteirizado com atraso definido por inferência. O transporte da Meta é local, com 30 ms até o aceite e 120 ms adicionais até o callback sintético. A duração entre o aceite e a entrega em um telefone real é medida separadamente.
- O gerador distribui os inícios das conversas durante o intervalo solicitado. Uma população de 1.000 pessoas nesse intervalo tem um perfil de carga diferente de 1.000 mensagens no mesmo instante. As duas réplicas do Runtime iniciam aquecidas.

## Verificações publicadas

A recuperação do Gateway 0.9.0 passou por cinco interrupções com PostgreSQL 17. A suíte exercitou a queda depois da submissão ao provedor e antes da gravação do aceite. O recibo correspondente desbloqueou a continuidade sem duplicar o envio. O Runtime fornece uma execução persistente por chave nas chamadas de espera pela mesma conversa. O Canais 0.95.0 persiste recibos antes do encaminhamento e conserva separadamente aceite, entrega e leitura. [Gateway](https://github.com/markanthony91/zerai-conversation-gateway/pull/14) · [Runtime](https://github.com/markanthony91/simple-agent-template/pull/99) · [Canais](https://github.com/markanthony91/zerai-channel-console/pull/246)

No teste real do FastCollect, uma sessão gerou um disparo com um identificador de mensagem. O aceite ocorreu 1,742 s depois do registro no Canais. O callback assinado de entrega chegou 19,035 s após esse registro e 24,620 s após o POST do portal. O callback de envio chegou depois da confirmação de entrega. A leitura seguia sem confirmação na consulta das 14h41 de Brasília. [Registro do teste real](https://trello.com/c/XWjDuPRl#comment-6b0b124577f4915fc27f52d2). Esta amostra mede um template de saída. A parte interativa do WhatsApp real requer amostras de turnos recebidos e respondidos pelo agente.

As três perguntas da Aurora chegaram pelo serviço de Playground ao Runtime publicado e ao Gemini. O primeiro fato correto apareceu no stream em 2,051 s para o prazo vigente, 1,323 s para o atendimento e 1,551 s para o prazo histórico. A leitura da página correta e uma chamada de modelo por pergunta foram verificadas em separado no mesmo artefato. A habilitação abrange somente o escopo 7. [Medições e fontes da Aurora](faq-publica-aurora.md)

## Interpretação dos resultados

São previstos quatro turnos por participante, registrados no denominador do canal mesmo quando o participante interrompe sua jornada. A saída preserva turnos iniciados, respostas válidas, ausentes, percentual em até três segundos e p95 das respostas válidas. As janelas agrupam conclusões. Durante o ensaio, um arquivo adjacente com extensão `.partial` guarda o progresso. O código de saída 0 exige integridade e o objetivo de 95% nos dois canais. O código 1 indica falha funcional e o código 2 indica que pelo menos um canal ficou abaixo da meta de tempo.

Na primeira execução longa, havia durações negativas ao cruzar horários de parede do banco e do webhook. A execução foi interrompida e seus percentis foram descartados. O gerador passou a usar o relógio monotônico para o intervalo completo do WhatsApp. O horário UTC de cada recibo continua no registro operacional.

## Reproduzir

Requer os projetos do Gateway e Canais com dependências instaladas, o Playground previamente compilado com Chromium disponível, o Python do Runtime, PostgreSQL e Redis no PATH. O relatório é gravado em um caminho novo. Executar a partir da raiz do repositório do Runtime.

```sh
PYTHONPATH=src:. python -m scripts.benchmark_channel_journeys.lab \
  --gateway ../zerai-conversation-gateway --channels ../zerai-channel-console \
  --playground ../zerai-portfolio-playground --users 1000 --spread 3600 \
  --model-seconds 1 --output /tmp/jornadas-1000.json
```

[Ensaio anterior de 12.600 turnos no Runtime](escala-sustentada-2026-11-28.md) · [Acompanhamento no Trello](https://trello.com/c/dyRIYqAd)
