# Fase 04 · Ordem por conversa e segurança dos efeitos

**PASS em homologação local em 01/12/2026.** O candidato do Gateway preservou dez mensagens rápidas e gerou um único turno, respeitou a pausa humana e processou 100 conversas independentes em paralelo. O Runtime executou outro lote de 100 conversas em dois processos. O Chat 1 segue na rota atual. A migração e os testes foram executados em PostgreSQL descartável, sem tráfego da Meta ou mudanças em produção. [PR do Gateway #16](https://github.com/markanthony91/zerai-conversation-gateway/pull/16)

## Ordem, agrupamento e retomada

- A ordem continua sendo a sequência de admissão do PostgreSQL, com os IDs Meta usados para deduplicar. O timestamp do provedor serve para a janela de validade de 24 horas e tolerância de relógio de um minuto. Uma mensagem admissível que chegou tarde entra na sua posição de admissão. A entrada cifrada e o ID de cada mensagem são preservados, inclusive após agrupamento ou pausa.
- O piloto de debounce do Gateway 0.10.0 é configurado por uma carteira. A configuração testada espera 2 s de silêncio, com teto de 3 s a partir da primeira mensagem, e junta até dez entradas consecutivas de texto. Entradas interativas ficam separadas. O padrão é desligado. O teto mede a espera adicional para agrupar, sem incluir backlog, polling, inferência ou entrega.
- O claim marca as mensagens agrupadas e registra o turno que as representa na mesma transação. A tentativa posterior usa a ordem, o conteúdo e a chave de idempotência do grupo original. O teste gravou dez mensagens com timestamps do provedor em ordem inversa, repetiu uma entrada e simulou lease vencido. Uma única resposta usou os dez trechos na ordem de admissão. A 11ª mensagem ficou para o próximo turno. Outra carteira continuou elegível imediatamente.
- O Gateway conserva a fila por conversa/contato, com token de claim e lease. O Runtime mantém sua trava de execução por thread e a ordem de admissão. Só o proprietário com lease válido pode iniciar a fase persistente que antecede o efeito. [Claim e agrupamento](https://github.com/markanthony91/zerai-conversation-gateway/blob/a02944f/src/store.js#L377) · [Claim do Runtime](../../src/simple_agent/oss_runtime.py#L1087)

## Handoff, outbox e reconciliação

- A API interna de administração `POST /internal/conversations/automation` pausa uma conversa do Gateway e incrementa a versão da automação. Entradas recebidas durante a pausa são registradas sem gerar turno. As pendências antigas passam a suprimidas. Retomar libera entradas novas. O teste rejeitou a preparação de uma resposta que chegou depois da pausa e impediu o envio da parte seguinte após pausar, retomar e receber um recibo tardio. [Pausa](https://github.com/markanthony91/zerai-conversation-gateway/blob/a02944f/src/store.js#L66) · [Autorização de envio](https://github.com/markanthony91/zerai-conversation-gateway/blob/a02944f/src/store.js#L511)
- A pausa foi validada pela API interna e pelo fluxo do banco. A ligação ao botão do operador em Canais e um ensaio com resposta humana real ficam pendentes. O Runtime tem cancelamento cooperativo, validado na regressão existente. Ações que já começaram antes da pausa podem ainda ser concluídas e exigem reconciliação.
- O Gateway prepara a resposta e suas partes num outbox transacional. Uma parte marcada como enviada ao transporte com resultado incerto fica aguardando recibo ou encerramento autorizado. Os testes com perda de confirmação e processo encerrado após aceite simulado preservaram uma única submissão e aceitaram o recibo tardio. A regressão de pagamento em PostgreSQL confirmou uma única proposta efetiva e uma única chamada ao transporte sintético de e-mail após concorrência e queda. Esses resultados não conferem garantia de execução única em provedores externos. [Outbox e recibos](https://github.com/markanthony91/zerai-conversation-gateway/blob/a02944f/src/store.js#L494) · [Regressão de pagamento](../../tests/integration_tests/test_postgres_payment_replay.py)

## Volume de testes

| Ensaio | Resultado |
| --- | --- |
| Gateway 0.10.0 com PostgreSQL, quatro workers e transporte simulado | 100 conversas independentes, 100 aceites simulados distintos, pico de 3 processamentos ativos. Migração 009, bloqueio de rota, handoff e recuperação aprovados. |
| Runtime OSS, duas réplicas e quatro vagas cada, modelo sintético de 200 ms | 100 conversas, 100 respostas, 100 runs, pico de 7 execuções simultâneas. Metade Web, metade caminho interno WhatsApp. p95 do primeiro conteúdo útil de 0,287 s e 0,550 s. Este ensaio de concorrência foi direto ao Runtime e não mede a espera do debounce ou a entrega Meta. |
| Regressão | 611 testes do Runtime aprovados e um teste Anthropic real omitido. 38 testes do Gateway aprovados, 80,84% de cobertura de linhas. Sintaxe, formatação e integração PostgreSQL aprovadas. |

## Reproduzir e publicar

Usar os bancos descartáveis da [Fase 02](fase-02.md). No Gateway, rodar `npm run check`, `npm run format:check`, `npm test` e `npm run test:postgres`. A integração aplica as migrações até a 009 e usa dados sintéticos. Para o ensaio direto do Runtime, executar:

```sh
python scripts/benchmark_oss_capacity.py --output /tmp/concurrent-100.json \
  --fair-queue --users 100 --arrivals 100 --spread 6 \
  --whatsapp-percent 50 --model-seconds 0.2 --replicas 2 --workers 4
```

A migração 009 preserva os registros existentes e tem timeout de cinco segundos. Em ambiente autorizado, aplicar a migração antes do candidato e manter a mesma configuração nas réplicas. Para rollback, desligar o debounce e drenar os grupos persistidos pelo candidato. Coordenar as pausas humanas ainda ativas antes de rodar uma versão que desconhece o controle por conversa. Preservar o schema e revisar partes sem confirmação. [Procedimento do Gateway](https://github.com/markanthony91/zerai-conversation-gateway/blob/a02944f/docs/deploy.md)

A Fase 05 aguarda autorização.
