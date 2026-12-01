# Relatório · Fase 00 · Auditoria de escala horizontal

**Status — PASS para o aceite da auditoria.** A meta de 1.000 conversas ativas a 33,33 mensagens por segundo permanece sem certificação. Consulta realizada em 01/12/2026, entre 01h46 e 01h59 BRT, no projeto Railway `agent-runtime-console`, ambiente `production`. Foram efetuadas consultas somente leitura e testes locais com dados sintéticos. O PR registra a auditoria em `docs/scaling/`. Implementação, deploy, mudanças de infraestrutura, desligamento do legado, teste de carga em produção e envios reais ficaram fora da fase. [Projeto Railway](https://railway.com/project/511a294c-8d6a-4906-bd26-e8e33011eac5)

## Inventário e identidade do código

O snapshot tem **21 serviços e 23 réplicas configuradas**, todos na região `us-east4-eqdc4a`. Há 20 deployments `SUCCESS` e um `SLEEPING`. A contagem de réplicas vem de `serviceManifest.deploy.multiRegionConfig`. O campo genérico `numReplicas` aponta 1 nos dispatchers que têm 2 no mapa regional. Para upload via CLI, o texto do deploy indica a revisão e os hashes de arquivos executáveis conferem com as revisões abaixo onde indicado. O hash valida os arquivos amostrados.

| Serviço | Deployment e revisão | Startup, volume e estado |
| --- | --- | --- |
| Agente de Homologação | `25892190` · `simple-agent-template@6e199e3` · cinco hashes conferidos | `simple_agent.startup` seleciona Uvicorn `simple_agent.oss_runtime:app`. Uma réplica com `/data`, quatro executores permanentes. `/info` retornou 200, papel `api`. |
| `zerai-runtime-burst` | `2c439264` · `6e199e3` informado no deploy | Uvicorn `simple_agent.burst_capacity:app` em modo worker-only. Uma réplica sem volume, quatro executores configurados, `SLEEPING`. Manifesto contém `/info` e drain de 240 s. Conteúdo em execução indisponível durante o sono e o serviço ficou em repouso. |
| `langgraph-simple-agent-clean` | `e8c2eb4a` · `simple-agent-template@bed9b116` via GitHub · três hashes conferidos | `simple_agent.startup` executa `langgraph dev`. Uma réplica, `/data`, oito jobs configurados e `/info` 200. Pacote 0.17.8. |
| `zerai-conversation-gateway` | `7f5cac41` · `290de1f` · cinco hashes conferidos | `npm start`, `src/main.js`. Uma réplica sem volume, quatro vagas por processo, worker ativo e `/health` 200 com ping PostgreSQL. |
| `zerai-channel-console` | `2fa3f6dd` · `1164853` · quatro hashes conferidos | `node src/main.js`. Uma réplica sem volume e `/health` 200, 0.97.1. Webhook público do WhatsApp e configuração de carteiras. |
| `zerai-api-gateway` | `2fe3897c` · `7f020aa` · dois hashes conferidos | `npm start`. Uma réplica sem volume, `/health` 200. Operação `isolated`, zero rotas ativas. |
| `zerai-outbound-dispatcher` | `e48c80d8` · `570194a` · quatro hashes conferidos | `src/main.js`, duas réplicas sem volume. `/health` confirma `synthetic_only` e o worker sintético está habilitado. |
| `zerai-dispatch-worker` | `bfd8c5d4` · `3c107ab` via GitHub · dois hashes conferidos | `node src/main.js`, duas réplicas sem volume. `/health` da réplica consultada indicou `enabled=true` e `state=disabled` na fila do endpoint. O loop faz polling HTTPS e o endpoint controla a liberação. |
| `zerai-okf-service` | `f81ea9aa` · `8f30ee0` · três hashes conferidos | `zerai-okf-service`, uma réplica com `/data`, `/healthz` 200 e pacote 0.9.2. Compila RAW, versiona e serve releases. |
| `zerai-decision-engine` | `65237669` · `17594ab` · hash de `src/main.ts` conferido | `node --experimental-strip-types src/main.ts`, uma réplica sem volume. `/health` 200 com modo `simulation`. |
| PostgreSQL e Redis | IDs de deployment `11e267a5`, `046002f2`, `f558188e`, `7fecba63` e `0fe10b87` | Quatro PostgreSQL 18 com volume e Redis 8.2 com `/data`, uma réplica cada. |
| `llm-tailscale-bridge` | `aff8075f` · imagem Tailscale 1.102.2 com digest no Railway | Uma réplica e `/var/lib/tailscale`. Manifesto com `/healthz`. O proxy está configurado nos runtimes. Throughput e o conjunto de rotas dependentes em operação ficaram pendentes. |
| Interfaces e serviços auxiliares | Playground `7de2f2f` no GitHub, Chat UI `1f31bee` no GitHub, Canais e OKF acima | O Playground e Chat UI usam o Runtime pelas rotas abaixo. Console Legado, Ingestion Service e Uptime Kuma não participam do percurso de resposta do WhatsApp mapeado. |

[Startup do Runtime](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/Dockerfile#L10-L19) · [Serviço API Gateway](https://github.com/markanthony91/zerai-api-gateway/blob/7f020aa/src/server.js#L7-L30) · [Polling do Dispatch Worker](https://github.com/markanthony91/zerai-dispatch-worker/blob/3c107ab/src/worker.js#L37-L92) · [Dispatcher sintético](https://github.com/markanthony91/zerai-outbound-dispatcher/blob/570194a/src/api.js#L29-L39)

## Fluxo atual do WhatsApp

```mermaid
flowchart LR
    Meta["Meta WhatsApp Cloud API"] -->|"webhook assinado"| Canais["Canais"]
    Canais -->|"ingresso interno de rota vinculada"| Gateway["Conversation Gateway"]
    Canais -->|"fluxo legado ainda configurado"| Legacy["langgraph dev"]
    Gateway --> Entrada[("Postgres · ingresso e partes")]
    Gateway -->|"turno com idempotência"| API["Runtime OSS API e 4 executores"]
    API --> Jobs[("Dados de Homologação · runs, sessões e checkpoints")]
    Jobs --> Burst["Worker burst sem volume"]
    API <-->|"recursos internos"| Burst
    API <--> Redis["Redis · sinalização e streaming"]
    Burst <--> Redis
    API --> Modelos["LLM e ferramentas"]
    API --> OKF["OKF · releases publicadas"]
    Burst --> Modelos
    Gateway -->|"envia partes persistidas"| Meta
    Meta -->|"recibos"| Canais
    Canais -->|"recibos correlacionados"| Gateway
```

1. Canais recebe o POST em `/webhooks/whatsapp-agent`, confere a assinatura e valida o evento. Para rotas gerenciadas, ele aguarda o resultado de `/internal/inbound` no Conversation Gateway. O gateway valida o vínculo do remetente com a rota, criptografa o payload e grava a entrada e o vínculo da conversa em transação antes do ACK. A deduplicação usa rota e ID do provedor. Rotas com fallback do remetente padrão passam pelo fluxo legado se o gateway não assumir a entrada. [Webhook de Canais](https://github.com/markanthony91/zerai-channel-console/blob/1164853/src/server.js#L518-L533) · [Roteamento e recibos](https://github.com/markanthony91/zerai-channel-console/blob/1164853/src/whatsapp-agent.js#L264-L394) · [Ingresso e gravação](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/app.js#L158-L185)
2. O Gateway usa `zerai_gateway.routes`, `conversations`, `inbound_messages` e `outbound_parts` na instância chamada **Postgres**. A faixa por contato e a sequência de admissão preservam a ordem. O claim utiliza `FOR UPDATE SKIP LOCKED`, lease de 60 s, token de propriedade e renovação. O worker dispara o turno com chave de idempotência e aguarda o resultado antes de persistir as partes da resposta. [Claim e partes](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/store.js#L292-L395) · [Worker](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/worker.js#L143-L249)
3. A API do Runtime grava `langgraph.oss_runs` em **Dados de Homologação** e usa Redis para notificar os workers e emitir streaming. `_claim_run` aplica justiça por canal/escopo, FIFO por thread e exclusão transacional. A lease é de 30 s. O runtime mantém conexão dedicada e locks de sessão durante a execução, com autocommit e transações curtas para escrita. O resultado final e o checkpoint são duráveis. Em perda de worker, a execução fica `failed/worker_lost` e exige reconciliação de efeitos antes de qualquer replay. [Fila e recuperação](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/src/simple_agent/oss_runtime.py#L1016-L1150) · [Checkpoint e lock por thread](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/src/simple_agent/oss_runtime.py#L934-L999)
4. O gateway transmite as partes em ordem, registra o aceite e reconcilia callbacks da Meta. Um envio com resultado incerto pode aguardar recibo ou decisão do operador. A primeira resposta aceita pelo provedor e a entrega ao aparelho têm relógios diferentes. O Outbound Dispatcher está em modo sintético em outra fila, e o Dispatch Worker atende a fila CSV do Recovery Decision Engine. [Transporte](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/transport.js#L174-L207) · [Reconciliação de recibo](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/store.js#L419-L492)

## Dependências para retirar o legado

- A configuração atual de **Canais** ainda aponta `WHATSAPP_AGENT_RUNTIME_URL` ao agente legado. A origem de homologação está separada em `HOMOLOGATION_AGENT_RUNTIME_URL`. A lista de escopos homologados observada é 2, 3 e 5, e a lista compartilhada do gateway é 5. A passagem efetiva depende do remetente e vínculo configurado. [Configuração de Canais](https://github.com/markanthony91/zerai-channel-console/blob/1164853/src/main.js#L65-L146)
- **Chat UI** tem `NEXT_PUBLIC_API_URL` no legado. **Playground** usa `LANGGRAPH_API_URL` para o escopo 1 e a URL do Runtime OSS no caminho de homologação, com escopos 2, 3 e 5. Inventariar quais portais e clientes externos dependem diretamente do domínio antigo antes de alterar DNS, fallback ou rotas.
- O agente legado ainda tem domínio próprio e volume `/data` com cerca de 11,5 GB reportados. O startup vincula o checkpoint do LangGraph a `/data/langgraph`. Sessão, simulador e OKF também têm caminhos de disco. A janela pública de dez minutos teve cinco respostas HTTP 2xx do serviço legado, sem classificação das rotas. Separar do aplicativo Console Legado, que é outro serviço. O plano de retirada exige cópia restaurável das threads, sessões, instruções, catálogo de ferramentas, releases e configurações, além de drenar filas e confirmar ausência de tráfego e consumidores. [Referências no agente legado](https://github.com/markanthony91/simple-agent-template/blob/bed9b116/src/simple_agent/startup.py#L22-L28) · [Rota do Playground](https://github.com/markanthony91/zerai-portfolio-playground/blob/7de2f2f/src/app/api/portfolio/list/route.ts#L30-L43)
- O worker novo sem volume usa `RUNTIME_REPLICA_STORAGE_URL` para ler ferramentas, fixtures e snapshots na origem de homologação. O cache local é descartável, mas a leitura da origem e seu volume ainda fazem parte da disponibilidade do caminho. Convém validar a versão fixada em dois workers e com o legado inacessível. [Armazenamento das réplicas](../worker-replicas.md)

## Baseline observado e limites

| Sinal | Leitura e interpretação |
| --- | --- |
| Conexões e pools | Dados de Homologação em PostgreSQL 18.6, limite 500, 3 reservadas e 6 conexões de cliente observadas. Canais usa Dados Operacionais, limite 500 e 4 conexões. Gateway e Outbound compartilham o Postgres chamado `Postgres`, limite 100 e 6 conexões na amostra. Runtime usa pool OSS padrão de 8, pool de sessão de 5 e até 4 conexões dedicadas de execução para os 4 slots configurados. O gateway limita seu pool a 3 por processo. Dimensionar pela soma dos pools e pela espera sob carga. |
| Redis | 8.2.10. RDB `save 60 1`, AOF desligado, `noeviction`, `maxmemory=0`. Perda de evento volátil afeta streaming e sinalização. PostgreSQL continua cobrindo inputs e resultados duráveis. A reconciliação de falhas precisa de teste. |
| Runtime nas últimas 24 h | 24 runs de sistema concluídos e 6 web, com 5 concluídos e 1 falho. p95 descritivo dos 5 web concluídos de 9,097 s e p95 de espera web bem-sucedida de 0,054 s. Nenhum job em fila/em execução na consulta. Amostra de 5 insuficiente para afirmar SLO. |
| Gateway | `/health` 200 e fila administrativa sem chegadas nos últimos 5 minutos, sem entradas na amostra de 24 h. Não há percentil recente calculável. Há duas rotas ativas com alvo de homologação no banco, nos escopos 2 e 5. A variável de destino Runtime de produção do gateway está ausente. |
| Railway infraestrutura | Amostra de CPU/RAM da consulta de 24 h, campo `current`. Agente legado cerca de 8.927 MB e 0,039 vCPU. Agente de Homologação 213 MB e 0,019 vCPU. Gateway de conversas 42 MB e 0,001 vCPU. São valores observados, com o workload baixo, e os limites reportados de 24 vCPU e 24.576 MB não representam teste de capacidade. |
| Deploy e drain | Manifesto do burst contém `/info` e 240 s para drain, e o do legado contém `/info`. Canais, Gateway de Conversas e OKF responderam a checagens internas, com caminho de healthcheck vazio no manifesto consultado. O Gateway tem limite de 10 s no trecho de shutdown do código, e o Runtime API aguarda até 3 s pelos executores no shutdown antes de fechar o pool. Validar os dois sob perda de processo e sob deploy. |
| Evidência sustentada reutilizável | Em 28/11, 1.000 conversas pré-abertas e 12.600 turnos em uma hora, 3,5 msg/s, dois processos × quatro executores, modelo simulado. p95 de 1,149 s Web SSE e 2,315 s WhatsApp **interno**. Na rodada curta de 4/s o p95 interno WhatsApp foi 7,584 s. O teste do Gateway com 1.000 entradas em ~60 s também usou Runtime de 0,4 s e Meta simulados. |

[Pools do Runtime](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/src/simple_agent/oss_runtime.py#L1621-L1679) · [Pool de sessões](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/src/simple_agent/services/postgres_session_store.py#L24-L40) · [Deploy e drain no Railway](https://docs.railway.com/deployments/deployment-teardown) · [Evidência de carga histórica](../evidence/escala-sustentada-2026-11-28.md) · [Benchmark do Gateway](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/docs/capacidade-whatsapp.md)

O novo perfil tem taxa **9,5 vezes** a do melhor ensaio sustentado. Com as hipóteses de 5 s de processamento médio e utilização de 70%, a fórmula do roadmap dá 238,10 vagas, arredondadas para **239**. As 4 vagas permanentes e as 4 condicionais atuais não sustentam essa hipótese. O gateway também ocupa uma vaga durante a espera do Runtime. Medir as duas etapas separadamente e levantar as quotas efetivas do provedor de modelo e da Meta antes de atribuir o limite a um serviço. Conta Meta, número, destinatário, RPM e TPM reais ficaram fora desta auditoria.

## Matriz de capacidade

| Capacidade | Situação em 01/12 | Próxima verificação |
| --- | --- | --- |
| Ingresso durável, deduplicação e ordem por conversa | Existente para as rotas do Conversation Gateway. | Testar ACK do webhook e volume aceito sob saturação. |
| Sessão e checkpoints PostgreSQL, versão das instruções por thread | Existente no OSS. | Alternar workers, snapshot e retomada em bases descartáveis. |
| Fair queue e execução paralela | Existente no OSS com 4 vagas permanentes. Burst sob demanda está em repouso. | Medir ganho 1→2 e decisão de admissão com carga sustentada. |
| Execução independente, pronta sem volume | Parcial. O burst tem modo worker-only e cache, com dependência da origem. | Homologar worker permanente, ausência do legado, origem indisponível e restabelecimento. |
| Recuperação de leases e efeitos | Parcial. Gateway reasume claims autorizados e reconcilia recibos. Runtime encerra lease perdida como falha para evitar replay inseguro. | Classificar transientes, DLQ ou reprocessamento seguro e idempotência de ferramentas por tipo de efeito. |
| Handoff, debounce, proteção contra sobrecarga e prioridade de campanhas | Parcial ou não verificado ponta a ponta. Existem faixa por contato, pacing e justiça por canal/escopo. | Demonstrar handoff e revalidação antes do envio. Ensaiar cobertura para mensagens rápidas, prioridade, limites e backlog. |
| Outbox e envio de respostas | Existente em partes persistidas e confirmação do gateway. Validação de entrega, repetição e falha usa transporte simulado nos testes. | Reconciliar perda de ACK e recibo negativo em duas réplicas e validar quota e entrega real em canário autorizado. |
| Rastreabilidade e observabilidade | Parcial. Há estado, IDs, tempos por etapa e métricas de fila e recibos. | Consolidar correlação, backlog, pool, p95/p99, quotas, tokens, custo e alertas sem dados pessoais. |
| Capacidade alvo, custos incrementais, RPO/RTO e HA | Não comprovados. | Executar as fases 06–08 com orçamento, perfis e falhas aprovados. |

## Validação e reprodução

- A identidade do código foi conferida por SHA-256 dos módulos executáveis nas revisões indicadas. Para repetir, compare `git show <commit>:<arquivo>` com o hash do arquivo correspondente no container e confronte com os metadados do deployment.
- Use `railway status -p 511a294c-8d6a-4906-bd26-e8e33011eac5 -e production --json` e `railway metrics -p 511a294c-8d6a-4906-bd26-e8e33011eac5 -e production --all --since 1d --cpu --memory --json` para o inventário e métricas. Para configurações, mantenha URLs e credenciais em memória e reporte somente flags autorizadas e nomes de serviços de destino. Leia `pg_stat_activity` por contagem, `oss_runs` por estado em janela limitada e `Redis CONFIG GET` apenas para política de persistência/cache. Use transações em modo somente leitura e timeout de consulta.
- Código `6e199e3` extraído para diretório temporário, `PYTHONPATH=src python -m pytest -q tests/unit_tests/test_burst_capacity.py tests/unit_tests/test_shared_worker_storage.py tests/unit_tests/test_session_backend.py tests/unit_tests/test_postgres_portfolio_session.py tests/unit_tests/test_benchmark_oss_capacity.py`. **23 testes passaram**.
- Gateway `290de1f` extraído para diretório temporário, `npm ci`, `npm run check` e `npm test`. **35 testes passaram**, 85,25% de cobertura de linhas. O ensaio com PostgreSQL e falha de processo está versionado em `tests/postgres.integration.js`; a evidência anterior está no relatório de capacidade. O teste de 30 minutos a 33,33 msg/s fica para a fase 08.
- A árvore de decisão reutiliza o Runtime OSS, PostgreSQL e a sinalização Redis. [ADR 0001](adr-0001-fila-e-runtime.md)

## Próxima fase, riscos e rollback

O menor passo é montar um canário privado e isolado a partir do Runtime já carregado no burst. Bloquear o acesso ao agente legado na topologia do canário e verificar criação de thread, carregamento de instruções e snapshots, consulta OKF, ferramentas de teste e handoff. Inventariar armazenamento local e consumidores reais do escopo 1. Preparar e testar restauração dos dados do legado antes de qualquer mudança de roteamento. Threads em andamento devem permanecer no proprietário original até drenagem, migração verificada ou encerramento operacional.

É necessário decidir se a origem com volume continuará servindo snapshots no primeiro piloto. O teste parte do esquema e das rotas atuais. Manifests de réplicas permanentes, alterações de configuração e migrações devem ser tratados nas fases correspondentes. A validação de um único endpoint de saúde e o benchmark com mocks não substituem as quotas nem o ensaio sustentado com reconciliação.

A fase 00 não requer rollback operacional, pois não alterou produção. O PR somente de documentação permanece aberto. O agente legado tem fonte GitHub em `main`, por isso a fase mantém a branch principal intacta. O rollback de documentação é fechar o PR ou reverter seu commit se for integrado. Para o canário posterior, manter rotas originais e remover apenas o roteamento do escopo de teste após drenar seus jobs; preservar sessões, esquema e resultados incertos para reconciliação. **Recomendação — fase 01 pronta para autorização como homologação isolada. Desligamento e certificação de escala permanecem bloqueados.**
