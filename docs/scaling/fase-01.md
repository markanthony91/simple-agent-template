# Fase 01 · Runtime OSS independente do legado

**PASS no desacoplamento em homologação local, em 01/12/2026.** Três turnos simultâneos foram concluídos pelo Runtime OSS, com uma API e dois workers em processos independentes. Os workers iniciaram com diretórios vazios e sem volume persistente. O teste rodou em uma rede Linux com apenas loopback, PostgreSQL e Redis descartáveis e provedor de modelo sintético. O kernel confirmou ausência de rota externa. O Runtime legado ficou fora do laboratório durante todo o ensaio.

**Chat do escopo 1 preservado.** A conferência do Railway mostrou o mesmo deployment `e8c2eb4a`, revisão `bed9b116`, status `SUCCESS` e `/info` com HTTP 200. O escopo 1 do Playground, o Chat UI e a rota padrão do WhatsApp em Canais ainda dependem do legado, conforme a [Fase 00](fase-00.md). A Fase 01 teve somente leituras de produção. A verificação do legado foi de disponibilidade, sem conversa real.

## Inventário e configuração

| Estado ou dependência | Fonte do Runtime OSS e comportamento dos workers |
| --- | --- |
| Assistants, System Prompt, Workflow e AGENTS.md | O PostgreSQL guarda a configuração ativa em `langgraph.legacy_assistants` e as versões em `langgraph.oss_assistant_versions`. O Runtime OSS lê essas tabelas diretamente. A conversa usa as instruções fixadas em seu contexto. [Leitura e contexto](../../src/simple_agent/oss_runtime.py#L235) · [Fixação](../../src/simple_agent/oss_runtime.py#L908) |
| Sessões, acordos, instruções de pagamento e recibos OKF | `SESSION_BACKEND=postgres` e `SESSION_DATABASE_URL`. `/data/sessions/sessions.sqlite3` pertence ao fluxo SQLite. OSS exige PostgreSQL no startup, inclusive no worker. [Inicialização](../../src/simple_agent/oss_runtime.py#L299) · [Seleção do backend](../../src/simple_agent/services/session_store.py) |
| Histórico, runs e checkpoints | PostgreSQL compartilhado. Redis participa da execução e sinalização. O caminho `/data/langgraph` corresponde ao modo legado e o startup OSS dispensa o symlink desse diretório. [Startup](../../src/simple_agent/startup.py) |
| OKF, catálogo de ferramentas e fixtures | O proprietário atual é a **API do Runtime OSS**, que ainda usa `/data/okf`, `/data/tools` e `/data/simulator`. O worker consulta a API por `RUNTIME_REPLICA_STORAGE_URL` com chave distinta da usada pelos clientes da API. O bundle OKF é imutável por ID e pode ficar no cache descartável do worker. O worker recusa iniciar se a origem estiver indisponível. [Contrato de armazenamento](../../src/simple_agent/services/replica_storage.py) · [Gates de startup e readiness](../../src/simple_agent/oss_runtime.py#L1595) |
| Credenciais e políticas por carteira | Canais valida o token de Runtime do escopo no envio de e-mail e o Runtime usa `CHANNEL_CONSOLE_RUNTIME_TOKEN_SCOPE_<id>`. Credenciais continuam no servidor. A validação local cobriu troca de escopo em sessão e as jornadas sintéticas de ferramentas. [Credencial por escopo](../../src/simple_agent/services/channel_console.py) |

O roteamento pode usar a configuração já existente no Gateway em `290de1f`. A rota por tenant e carteira declara `runtime_target=homologation`, ligado a `HOMOLOGATION_RUNTIME_URL` e ao Assistant daquele escopo. O destino ausente gera `runtime_target_unavailable`. O Gateway confere o Assistant, o vínculo do contato e o estado ativo da rota. As regressões cobriram pausa de automação, rota revogada antes ou durante envio e o contrato de conclusão da resposta. A compatibilidade com o Chat UI legado fica para a virada, assim como um teste integrado de handoff humano com os clientes reais. [Rota e vínculo](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/app.js#L94) · [Transporte](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/transport.js#L18) · [Revalidação pelo worker](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/worker.js#L1)

## Backup e ensaio de recuperação

- Em produção, a inspeção de presença por SSH confirmou `/data/langgraph`, `/data/sessions/sessions.sqlite3`, `/data/okf`, `/data/tools` e `/data/simulator`. A API do Railway listou um backup do volume, `d5230819` de **02/10/2026 às 01:03 UTC**, sem agendamento retornado. O backup é anterior aos dados atuais. [API de consulta de volumes e backups](https://docs.railway.com/integrations/api/manage-volumes)
- Os arquivos históricos restritos de sessões, Assistants e estado de threads conferiram com os SHA-256 publicados na documentação de outubro. Eles foram preservados no local de origem. [Exportação anterior](../OSS_CHECKPOINT_CANARY_2026-10-02.md) · [Hashes SQLite](../POSTGRES_SESSION_BACKFILL_2026-10-02.md)
- O ensaio local criou uma cópia consistente de SQLite em modo WAL e restaurou duas sessões, um acordo, uma instrução e um recibo OKF em PostgreSQL. A validação comparou os registros e testou que uma segunda importação recusa destino preenchido. [Teste de restauração](../../tests/unit_tests/test_migrate_sqlite_snapshot.py)
- O ensaio de histórico importou um Assistant e dois estados sintéticos em um segundo banco. A releitura em outro processo conferiu um checkpoint retomável com duas mensagens e uma thread com erro preservada só no arquivo. Foram usadas as rotinas versionadas de [importação de Assistants](../../scripts/import_legacy_assistants.py), [ensaio em memória](../../scripts/rehearse_legacy_threads.py), [importação de estados](../../scripts/import_legacy_thread_states.py) e [releitura](../../scripts/verify_legacy_thread_states.py).

## Validação reproduzível

Código de aplicação do Runtime OSS em `6e199e3` e do Gateway em `290de1f`, conforme a Fase 00. Em uma rede de teste sem rota externa, preparar PostgreSQL 17 e Redis 8 locais. Usar dois bancos novos para o Runtime, com `OSS_REDIS_TEST_DATABASE_URL` para o canário e `OSS_LEGACY_RESTORE_TEST_DATABASE_URL` para a restauração. A restauração requer banco local vazio chamado `scaling_restore`. Fornecer `OSS_REDIS_TEST_URL` para o Redis de teste.

```sh
PYTHONPATH=src:. python -m pytest -q -rxXs \
  tests/integration_tests/test_shared_worker_storage.py \
  tests/integration_tests/test_independent_replica_storage.py \
  tests/integration_tests/test_mixed_portfolio_graph_journeys.py \
  tests/unit_tests/test_replica_storage.py tests/unit_tests/test_session_backend.py \
  tests/unit_tests/test_migrate_sqlite_snapshot.py
```

No Gateway, executar `npm test` e `npm run test:postgres` com `DATABASE_URL` apontando para seu próprio banco descartável e vazio. **Resultado · 12 testes do Runtime, 35 do Gateway e integração PostgreSQL do Gateway aprovados.** O Gateway mediu 85,25% de cobertura de linhas. O teste misto do Runtime emitiu avisos de serialização Pydantic do campo `context` e concluiu as asserções. A execução comprova o desacoplamento do agente legado. A capacidade de 1.000 conversas e a substituição da API proprietária do volume têm validação própria.

Para repetir o ensaio de histórico, usar um banco local vazio separado em `SESSION_DATABASE_URL`, backend PostgreSQL e `LANGGRAPH_STRICT_MSGPACK=true`. Configurar os caminhos de OKF, tool registry e simulador em diretórios temporários e configurar o modelo sintético no loopback. Usar um gzip com a lista de Assistants e outro com JSONL de threads sintéticas `agent`, uma `idle` e uma `error`, com mensagens. Passar o SHA-256 de cada gzip para as rotinas acima e executar a releitura em novo processo. Os scripts exigem o ID do serviço de homologação como guarda. No ensaio ele foi definido apenas no processo isolado.

## Retirada do legado e rollback

1. Em janela aprovada, preparar backup do volume e exportação da API viva para destino restrito e criptografado. Registrar deployment, data, SHA-256 e totais por categoria. Incluir Assistants e versões, histórico, SQLite via `sqlite3.Connection.backup`, OKF, catálogo de ferramentas e simuladores. Guardar referências de credenciais em cofre. O LangGraph legado pode manter estados recentes em memória, por isso a exportação da API é necessária junto ao backup de volume.
2. Validar a restauração em banco e armazenamento isolados. Comparar sessões, acordos, instruções, recibos, Assistants, estados finais e checksums dos arquivos. As threads interrompidas ficam arquivadas para consulta. Drenar ou reconciliar gravações da janela antes da troca. Conferir todos os consumidores do legado, incluindo o escopo 1.
3. Em piloto futuro, salvar a associação original de cada rota e bloquear apenas novas admissões do piloto em caso de regressão. Drenar jobs e reconciliar resultados incertos antes de restaurar a rota, o Assistant e seu destino originais. Preservar ambos os conjuntos de dados. O legado e OSS não replicam escritas entre si. Conversas abertas após uma troca exigem reconciliação antes de retornar.
4. Solicitar aprovação separada para desligar o legado após comprovar restauração atual, ausência de consumidores e rollback. O ensaio local não exige rollback operacional. O PR inclui documentação e testes e permanece fora da branch de deploy.

O snapshot atual de produção e a restauração desse snapshot continuam pendentes para a retirada. A Fase 02 aguarda autorização.
