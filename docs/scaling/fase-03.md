# Fase 03 · Fila durável e recuperação de workers

**PASS em homologação local em 01/12/2026.** Duas réplicas do Runtime OSS trabalharam com o mesmo PostgreSQL. A réplica A foi encerrada com `SIGKILL` após o primeiro fragmento do modelo. A réplica sobrevivente concluiu seu turno em 0,349 s após a queda. O turno órfão chegou a `failed / worker_lost` em 3,234 s após a queda, sem uma segunda chamada ao modelo. O ensaio usou o código de aplicação `6e199e3`, PostgreSQL e Redis descartáveis, modelo sintético e rede local sem saída. O Chat 1 segue na rota da Fase 01.

## Contrato e fonte durável

| Etapa | Contrato comprovado |
| --- | --- |
| Entrada WhatsApp | O Gateway valida HMAC no webhook Meta ou autentica o encaminhamento do Canais. Revalida o vínculo de WABA, número, contato, tenant, carteira e Assistant. Cifra o conteúdo e insere antes de confirmar uma entrada enfileirada. O ID de mensagem Meta é único no banco e uma repetição não cria outro job. [Webhook e ingestão](https://github.com/markanthony91/zerai-conversation-gateway/blob/738eed1/src/app.js#L388) · [Persistência](https://github.com/markanthony91/zerai-conversation-gateway/blob/738eed1/src/store.js#L271) |
| Identidade e rastreabilidade | O WhatsApp mantém `meta_message_id → inbound_id → conversation_id/thread_id`. O Gateway usa o UUID de entrada como chave de idempotência para o Runtime quando o destino anuncia esse recurso. A entrega usa `inbound_id` + índice de parte na referência opaca. O Runtime persiste `run_id`, thread, Assistant, canal, escopo da fila, sequência, executor e horários. O vínculo de tenant vem da sessão e rota. As instruções ficam fixadas na thread. A linha do run não materializa uma versão completa de todos os recursos do Assistant. [Transporte por versão do contrato](https://github.com/markanthony91/zerai-conversation-gateway/blob/738eed1/src/transport.js#L78) · [Admissão OSS](../../src/simple_agent/oss_runtime.py#L1016) |
| Fila do Gateway | PostgreSQL mantém `pending`, `processing`, `sending`, `accepted`, `failed` e `blocked`. Um retry é um `pending` com próxima data e contador. `blocked` e `failed` preservam o motivo para revisão. O estado `accepted` é aceite do provedor. A entrega usa o recibo correlacionado. O claim usa transação curta, `SKIP LOCKED` e token de propriedade, com lease de 60 s renovado a cada 20 s. Retoma requisições seguras e partes ainda pendentes. Partes já tentadas e de resultado incerto permanecem em reconciliação. [Claim e renovação](https://github.com/markanthony91/zerai-conversation-gateway/blob/738eed1/src/store.js#L304) · [Procedimento do Gateway](https://github.com/markanthony91/zerai-conversation-gateway/blob/738eed1/docs/deploy.md) |
| Fila do Runtime | PostgreSQL mantém `queued`, `running`, `succeeded`, `failed` e `cancelled`. O claim usa `SKIP LOCKED` e trava vinculada à conexão do executor, com lease de 30 s e heartbeat a cada 5 s. Quando o dono desaparece, o run vencido termina em `worker_lost`. Os próximos turnos podem avançar, e o mesmo run permanece consultável sem replay automático de uma ação possivelmente concluída. [Expiração](../../src/simple_agent/oss_runtime.py#L1074) · [Claim](../../src/simple_agent/oss_runtime.py#L1087) |
| Redis e reconstrução | Redis sinaliza e difunde eventos SSE. Jobs e resultados finais continuam no PostgreSQL. A nova regressão forçou falha de `LPUSH`, `BRPOP` e `PUBLISH`: o job enfileirado foi encontrado pelo polling e executado uma única vez. O teste simula falha de notificações, enquanto o ensaio de queda de réplica usa Redis real. O Runtime pode sinalizar indisponibilidade no `/info` e recusar novas streams quando falha a inscrição inicial. [Regressão sem sinalização](../../tests/integration_tests/test_oss_redis_queue.py#L16) · [Fallback por polling](../../src/simple_agent/oss_runtime.py#L1266) |

## Ajuste no Gateway 0.9.1

A falha contínua na consulta da rota anteriormente voltava à fila sem limite. O candidato 0.9.1 limita a cinco retries, espaçados por 30 a 40 s com jitter, com o mesmo limite no retry recuperável do Runtime. Ao esgotar o limite, um item que ainda pode ter executado o Runtime fica em `processing_review_required`. Um item cujo Runtime ainda não começou fica em `route_lookup_retry_exhausted`, com autorização de reprocessamento pelo admin apenas depois de restaurar a rota. A ação altera o mesmo registro, preservando a posição, a chave e a deduplicação. O banco recusa qualquer item com modo de Runtime, resposta, aceite ou partes persistidas. A recuperação de um envio incerto continua pelo recibo ou encerramento autorizado, preservando o histórico. [PR do Gateway #15](https://github.com/markanthony91/zerai-conversation-gateway/pull/15)

Na integração, cinco adiamentos mantiveram o contato fora da fila elegível durante a espera. Na sexta falha ele foi bloqueado. Das duas solicitações concorrentes de reprocessamento, apenas uma foi aceita. Depois da recuperação da rota houve uma execução e um único envio simulado. A suíte também exercitou disputa de claims, `SIGKILL` antes e após preparar uma resposta, duplicidade de webhook e reconciliação de envio de resultado incerto.

## Fair queue e pressão

- A fila justa alternou canal e carteira sob concorrência. Os testes de Gateway confirmaram que um contato adiado segura apenas sua ordem e que outros contatos continuam progredindo. A disputa por claims não entregou a mesma mensagem a dois workers.
- Num ensaio curto com 12 conversas, dois slots e 36 turnos, o pico observado foi 10 jobs enfileirados. Os 36 concluíram com 36 chamadas de modelo e 36 runs persistidos. Pela medição monotônica, a espera p95 foi 3,80 s. O primeiro conteúdo útil teve p95 de 3,00 s na Web e 4,53 s no caminho interno WhatsApp. A contagem de 3 s partiu da requisição efetiva. A latência de entrega Meta ficou fora do ensaio. Três amostras de relógio do banco ficaram fora dos limites do cliente e foram excluídas da interpretação de latência.
- O limite de vagas impede crescimento da concorrência em execução. A fila persistida absorve excesso e o Gateway limita o tamanho de cada requisição. Faltam cotas de admissão por backlog de tenant e uma garantia de prioridade quando campanhas e atendimento disputam a mesma cota de provedor. Campanhas usam fila separada, condição que preserva a separação de jobs no banco. A pressão compartilhada no provedor fica para validação de quotas nas próximas fases.

## Reproduzir e publicar com segurança

No Runtime, com PostgreSQL e Redis locais descartáveis, executar a regressão da [Fase 02](fase-02.md) e as rotinas de capacidade abaixo. Usar `initdb`, `postgres` e `redis-server` disponíveis no shell e desabilitar saída de rede do laboratório. O script de capacidade cria sua própria base.

```sh
python scripts/benchmark_oss_capacity.py --output /tmp/replica-loss.json --replica-loss --fair-queue
python scripts/benchmark_oss_capacity.py --output /tmp/mixed-queue-pressure.json --fair-queue \
  --users 12 --arrivals 36 --spread 5 --whatsapp-percent 50 --model-seconds 0.5 \
  --replicas 2 --workers 1
```

No Gateway, executar `npm run check`, `npm run format:check`, `npm test` e `npm run test:postgres` com banco descartável vazio. O candidato usa o schema existente. Em um rollout autorizado, guardar o deployment anterior e inspecionar leases, jobs em revisão e partes incertas antes e depois. Para voltar ao 0.9.0, manter as tabelas, drenar o worker atual e registrar as entradas bloqueadas pelo novo motivo para revisão operacional. A versão anterior não oferece o endpoint de reprocessamento novo.

**Regressão.** O Runtime aprovou 611 testes. O teste que chama Anthropic real ficou fora do laboratório sem saída. O Gateway aprovou 37 testes, com 84,90% de cobertura de linhas, além da integração PostgreSQL e das verificações de sintaxe e formatação.

O aceite técnico desta fase é local. O PR do Gateway permanece aberto, a execução de campanhas reais fica fora da validação e a Fase 04 aguarda autorização.
