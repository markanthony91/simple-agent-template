# Capacidade sustentada em duas carteiras

Em 28/11/2026, o laboratório usou 2 processos Uvicorn com 4 executores cada, PostgreSQL e Redis descartáveis e distribuição justa entre as carteiras. Entre os participantes, 90% usaram a rota de espera do WhatsApp e 10% usaram streaming web. O modelo local emitiu o primeiro trecho após 1 s e terminou após 2 s.

## Patamares de entrada

Cada linha corresponde a 200 mensagens, com um turno por conversa. A meta é entregar a primeira resposta útil em até 3 s para pelo menos 95% dos turnos **de cada canal**. Nesta tabela, web mede até o primeiro texto SSE e WhatsApp até o texto completo devolvido pelo Runtime ao chamador. Os recibos de entrega ao aparelho são avaliados separadamente.

| Entrada em mensagens/s | Web p95 | WhatsApp interno p95 | Web em até 3 s | WhatsApp interno em até 3 s | Pico na fila |
|---|---:|---:|---:|---:|---:|
| 2,5 (primeira rodada) | 4,742 s | 9,950 s | 17/20 | 97/180 | 16 |
| 2,0 (controle) | 1,144 s | 2,312 s | 20/20 | 180/180 | 1 |
| 2,5 (repetição) | 1,157 s | 2,311 s | 20/20 | 180/180 | 1 |
| 3,0 | 1,102 s | 2,308 s | 20/20 | 180/180 | 1 |
| 3,5 | 1,239 s | 2,554 s | 20/20 | 180/180 | 1 |
| 4,0 | 3,047 s | 7,584 s | 18/20 | 39/180 | 19 |

A variação entre as duas rodadas de 2,5/s acompanha o crescimento da fila naquele intervalo. O laboratório compartilhava o host WSL com outras atividades. A causa dessa variação não foi isolada.

## Jornada funcional

Um teste com o grafo real intercalou seis turnos entre duas carteiras sintéticas que compartilhavam uma árvore OKF. Cada uma encontrou seu próprio horário de atendimento. A tentativa de ler a política da outra carteira foi bloqueada. Quatro parcelas excederam a política e geraram zero acordos. A confirmação à vista levou a uma retomada e produziu exatamente uma oferta, um acordo e um PIX de simulação, todos na carteira correta. A rede estava bloqueada para o teste. O modelo forneceu escolhas de ferramenta roteirizadas. [Teste do grafo](../../tests/integration_tests/test_mixed_portfolio_graph_journeys.py)

## Experiência por canal

| Percurso e amostra | Medição | Interpretação |
|---|---|---|
| Playground local, 3 conversas de 4 turnos em Chromium | Primeiro texto visível entre 1,039 e 1,105 s, mediana 1,053 s, p95 1,105 s. Resposta completa p95 2,106 s. 12/12 primeiros trechos apareceram dentro de 3 s | A interface, o proxy e a sessão Redis rodaram de verdade. O Runtime de teste aguardou 1 s antes de emitir o primeiro trecho e outro segundo antes de terminar. [Amostras e reprodução](https://github.com/markanthony91/zerai-portfolio-playground/pull/32) |
| Aurora, FAQ pública com Gemini real | 5,029 s até o primeiro texto, 5,069 s no total. Duas chamadas a `okf_index`, uma a `okf_search`, quatro inferências HTTP 200 | A própria consulta ultrapassou os 3 s antes de incluir fila HTTP, navegador ou WhatsApp. |
| Aurora, retomada na mesma sessão | 1,541 s até o texto, 1,554 s no total. Uma inferência HTTP 200, nenhuma ferramenta | O grafo conservou os dois turnos. A primeira resposta mencionou 30 e 45 dias, e a retomada informou 45. A sonda registra os números citados. Identificar se o texto distinguiu prazo histórico e vigente exige revisão semântica. |
| Gateway local, 40 contatos em rajada | Com 4 vagas, p95 10,505 s e 8/40 dentro da meta. Com 20 vagas, p95 2,500 s e 40/40 | Transporte e Runtime simulados. Aumentar vagas transfere demanda ao Runtime e ao provedor. |
| WhatsApp hospedado, 21–28/11 | Três primeiras respostas do gateway tiveram recibo final de leitura no escopo 5. Ingresso até registro de leitura em 8,291 s, 11,172 s e 22,769 s | Canais retém o último status. Ao avançar a leitura, substitui o horário anterior de entrega. O tempo de leitura inclui o comportamento da pessoa. |

A sonda de FAQ consultou o assistente do escopo 7 via rota normal de resolução de modelo e usou o grafo em um processo separado de homologação, com checkpoint em memória e ferramentas restritas à leitura de conhecimento. O modelo registrado nos dois turnos foi `google/gemini-3-flash-preview`. As medições acima têm relógios e fronteiras próprios. Somar seus percentis não produz um p95 ponta a ponta.

No teste de interrupção do gateway, um segundo processo continuou atendendo outro contato. O próximo turno do contato interrompido ficou pendente tanto após a captura do trabalho quanto após o início do envio. O novo webhook duplicado foi suprimido nos dois casos. Antes de aumentar réplicas do gateway para disponibilidade, é preciso recuperar trabalho interrompido antes do envio e reconciliar envios de resultado incerto. [Ensaio e reprodução do gateway](https://github.com/markanthony91/zerai-conversation-gateway/pull/13)

## Reprodução da consulta na Aurora

```sh
python3 scripts/probe_aurora_route/parallel.py preflight
python3 scripts/probe_aurora_route/railway_probe.py faq-followup
```

O segundo comando usa inferência real. Ele valida o assistente de homologação e o escopo, executa dois turnos na mesma conversa de teste e limita a nove tentativas de inferência.
