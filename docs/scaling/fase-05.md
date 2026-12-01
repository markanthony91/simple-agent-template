# Fase 05 · Runtime API e pool de workers

**PASS em homologação local em 01/12/2026.** O Runtime 0.23.0 aceitou o turno via HTTP 202 enquanto a execução de chat estava indisponível. Dois workers privados assumiram turnos distintos, com as sessões no PostgreSQL e os recursos publicados servidos pela origem. A API continuou executando o grafo administrativo. O Chat 1 segue na rota atual.

## Separação e limites

| Componente | Contrato do candidato |
| --- | --- |
| API com volume | Admite e consulta turnos. Com `OSS_RUNTIME_SEPARATE_CHAT_WORKERS=true`, executa os grafos administrativos, incluindo OKF/RAW. A flag vem desligada. `POST /threads/{thread_id}/runs` confirma a gravação antes da inferência e devolve a URL de status. O UUID de idempotência é compartilhado com `/runs/wait`. Repetições conflitantes retornam HTTP 409. Os contratos existentes de wait e SSE permanecem disponíveis. |
| Worker privado | Reutiliza `OSS_RUNTIME_WORKER_ONLY=true` e o mesmo executável. Executa chat, sem volume persistente. Sessões, instruções e checkpoints continuam compartilhados. As versões OKF são fixadas pelo ID. Cache, ferramentas e fixture seguem o contrato de leitura da origem validado nas fases anteriores. |
| Vagas e carteira | `OSS_RUNTIME_WORKERS` limita vagas por processo. `OSS_RUNTIME_CHAT_SCOPE_CONCURRENCY` limita execuções simultâneas de chat por escopo identificado no banco. Grupos sem escopo conhecido continuam sujeitos às vagas do worker. Todos os consumidores de chat precisam usar o mesmo limite para que valha em toda a fila. Um limite de 1 manteve um segundo turno da mesma carteira em espera, enquanto outra carteira avançou. |
| Conexões e dependências | Orçar os pools `OSS_RUNTIME_DB_POOL_SIZE` e `SESSION_DATABASE_POOL_SIZE`, mais uma conexão dedicada por vaga ativa e margem operacional. O ensaio usou pools de 3 e 2 por processo. Cada conexão de modelo mantém seu timeout `LLM_*READ_TIMEOUT_SECONDS` e zero retries no cliente. O acesso às ferramentas segue `allowed_tools` e os timeouts dos respectivos serviços, como 15 s em Canais/OKF por padrão e 8 s para leitura do armazenamento compartilhado. A limitação global por provedor/modelo, RPM e TPM depende das cotas reais da Fase 07. |

## Prontidão, encerramento e recuperação

`/livez` verifica o processo. `/info` verifica PostgreSQL, Redis, disponibilidade dos executores locais e, nos workers, a origem compartilhada. A API separada pode continuar admitindo quando o pool de chat está indisponível. Conferir a prontidão dos workers separadamente para aferir capacidade de execução.

O ensaio encontrou uma corrida durante SIGTERM. O Uvicorn fechava a porta antes de o lifespan sinalizar parada e um worker ainda pegava o próximo turno. O novo entrypoint `simple_agent.serve_oss`, usado pelo Docker OSS e pelo filho do burst, sinaliza o drain antes de fechar conexões. Se o shutdown coincidir com a aquisição do lease, o worker devolve o turno ainda não iniciado à fila. O trabalho em curso recebe uma janela configurável de até 210 s por padrão. Se exceder o prazo, o processo termina e o PostgreSQL encerra o run perdido pelo lease com `worker_lost`. Reconciliar efeitos incertos antes de qualquer repetição.

No laboratório, um worker terminou o turno que já estava executando e o outro assumiu o próximo. O worker reiniciado retomou a conversa com o histórico confirmado. Para testar o prazo excedido, foi configurado drain de um segundo com o modelo retido. Após a saída, o teste antecipou o vencimento do lease no banco descartável e conferiu `worker_lost` sem chamada duplicada ao modelo. O ensaio de burst ativou o supervisor existente e terminou 30 turnos, dos quais 22 na origem e 8 no burst, com pico de 8 execuções. O primeiro claim do burst ocorreu 3,885 s após o wake. O pico com partida a frio ficou acima da meta de 3 s. Esta medição é local com provedor simulado.

## Reprodução e rollout

Com os bancos descartáveis da [Fase 02](fase-02.md), usar `OSS_REDIS_TEST_DATABASE_URL` e `OSS_REDIS_TEST_URL` em loopback e executar:

```sh
PYTHONPATH=src:. python -m pytest -q tests/integration_tests/test_oss_separated_workers.py
PYTHONPATH=src:. python scripts/benchmark_burst_ramp.py \
  --output /tmp/phase05-burst.json --users 30 --spread 0 --model-seconds 1.2
```

**Regressão final.** 612 testes passaram em PostgreSQL e Redis locais. O teste que chama Anthropic real ficou fora do laboratório. O teste de lease usa um vencimento artificial no passado para ficar independente de pequenas correções no relógio do banco. A validação também conferiu Ruff e a versão no lock.

Para habilitar a separação em rollout autorizado, subir os consumidores de chat primeiro, validar `/info`, compatibilidade do schema e recursos da origem. Habilitar a flag na origem e conferir a fila de chat e os grafos administrativos. Em rollback, desabilitar a separação na origem para ela voltar a processar chat. Depois, drenar os workers. Se houver clientes usando a entrada HTTP 202, migrá-los de volta ao wait ou SSE antes de restaurar um binário anterior ao 0.23.0. Preservar PostgreSQL, Redis e a identidade dos turnos. A Fase 06 é a etapa de testar réplicas hospedadas.
