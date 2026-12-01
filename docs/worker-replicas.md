# Réplicas de execução do chat

O serviço Runtime com volume continua recebendo as chamadas do Playground e do gateway. Ele cria a thread, fixa o snapshot no PostgreSQL e aceita operações administrativas. Uma réplica de execução adquire um turno da fila compartilhada, carrega o estado pelo ID da thread e publica os eventos de streaming no Redis. O código do grafo verifica a carteira e as ferramentas permitidas.

| Configuração | Runtime com volume | Serviço de execução independente |
|---|---|---|
| Imagem | Mesma versão do Runtime | Mesma versão do Runtime |
| Disco | Volume atual com OKF, simulador e catálogo de ferramentas | Disco efêmero por réplica |
| `OSS_RUNTIME_WORKER_ONLY` | `false` | `true` |
| `OSS_RUNTIME_ENABLED`, `SESSION_BACKEND`, `LANGGRAPH_STRICT_MSGPACK` | `true`, `postgres`, `true` | Mesmos valores |
| PostgreSQL, Redis e chave de roteamento ao modelo | Ambiente atual | Mesmo banco, DB lógico do Redis, configuração de sessão e credenciais de inferência/tools do piloto |
| `RUNTIME_REPLICA_STORAGE_TOKEN` | Chave de serviço dedicada com pelo menos 32 caracteres | Referência ao mesmo segredo |
| `RUNTIME_REPLICA_STORAGE_URL` | Vazia | Origem privada do serviço com volume, incluindo a porta |
| `OSS_RUNTIME_PARALLEL_ASSISTANTS` | Restrição dos workers adicionais do piloto | Lista dos UUIDs autorizados para todos os workers desta réplica. Vazia permite todos os assistentes de conversa |
| `OSS_RUNTIME_WORKERS` | Configuração atual | Executores por réplica dentro do orçamento do PostgreSQL |

## API separada do chat no Runtime 0.23.0

Para o piloto, definir `OSS_RUNTIME_SEPARATE_CHAT_WORKERS=true` na origem com
Redis habilitado. A origem admite turnos e executa OKF administrativo/RAW.
Serviços com `OSS_RUNTIME_WORKER_ONLY=true` executam os turnos de chat.
Com a opção desligada, a origem mantém seu papel combinado.

`POST /threads/{thread_id}/runs` devolve HTTP 202 e `Location: /runs/{run_id}`
depois de gravar o turno no PostgreSQL. `Idempotency-Key`, quando usado, é um UUID
com o mesmo contrato de `/runs/wait`. Os formatos de wait e SSE existentes
continuam disponíveis.

`/livez` verifica o processo. `/info` verifica a prontidão local e informa
papel, execução de chat e vagas. A prontidão da origem indica capacidade de
admissão. Conferir os workers individualmente para verificar execução.
Definir o mesmo `OSS_RUNTIME_CHAT_SCOPE_CONCURRENCY` em todos os processos que
executam chat. Zero deixa o limite desativado.

Para um worker permanente, usar `python -m simple_agent.serve_oss`. Esse
entrypoint interrompe claims no início do shutdown. O supervisor
`simple_agent.burst_capacity:app` usa o mesmo entrypoint para o filho.
O worker espera até `OSS_RUNTIME_WORKER_DRAIN_SECONDS` (210 s por padrão).
Configure a janela do host acima desse valor. Jobs que excederem a janela
seguem a recuperação de lease, que registra `worker_lost` e preserva a
reconciliação de efeitos incertos. [Validação da Fase 05](scaling/fase-05.md)

## Ativação controlada

1. Confirme as versões existentes no volume com `scripts/audit_replica_storage.py --postgres --scope 7`. A origem precisa conter todos os snapshots referenciados pela carteira que receberá tráfego.
2. Publique primeiro a origem com a chave dedicada. A API pública mantém o endereço atual. Crie o serviço de execução sem domínio público e sem volume, com Redis habilitado e acesso privado à origem. Comece com o UUID do assistente de homologação na lista e uma réplica.
3. Consulte o `/info` privado do serviço de execução. Ele deve indicar `role=worker` e `shared_storage=true`. A leitura do catálogo na origem, o PostgreSQL, o Redis e as threads de execução participam da prontidão.
4. Abra uma conversa, publique uma nova versão na origem e confirme em outra réplica que a thread antiga lê sua versão e que a nova lê a versão publicada. Altere a fixture e a habilitação de uma ferramenta para verificar as leituras mutáveis. Observe a fila, as conexões do banco, o primeiro texto e os erros do provedor antes de aumentar réplicas.
5. Aumente as réplicas apenas no serviço de execução. No retorno à configuração anterior, deixe os turnos concluírem antes de reduzir a contagem até zero. A API com volume segue atendendo a fila.

O trabalhador consulta a fixture da carteira e a habilitação das ferramentas na origem. Um snapshot publicado é lido pelo ID, validado, instalado atomicamente e reutilizado no disco efêmero da réplica. O fechamento desse disco requer apenas nova leitura. Alterações em uma fixture passam a valer para a próxima sessão, conforme a regra de contexto fixado. A credencial interna pode ler o conteúdo publicado e as fixtures das carteiras do serviço. Restrinja seu acesso aos processos confiáveis do Runtime. O endpoint aceita GET em recursos específicos e rejeita a chave da API normal. O serviço de execução expõe somente a prontidão e deixa os grafos de RAW e administração para a origem.

A origem é uma dependência para novas leituras. Se perder acesso à origem, o worker deixa de adquirir trabalho após a checagem de prontidão. Uma execução que já depende de uma leitura pode falhar. Consulte o estado do turno antes de repetir uma operação com efeito externo. A cópia local de snapshots não recupera versões já ausentes no volume. [Auditoria do volume e dos limites de conexão](evidence/aurora-replica-storage-2026-11-28.md)

## Busca de conhecimento da Aurora nos dois executores

O piloto do escopo 7 usa `OKF_RAW_PILOT_SCOPE_ID=7` para buscar na raiz da instituição e `OKF_PUBLIC_FAQ_SCOPES=7` para a leitura antecipada de FAQ. Configure os dois valores tanto na origem quanto no serviço de expansão. O worker obtém o snapshot pelo armazenamento compartilhado. A seleção da raiz depende do ambiente do processo que executar o turno.

Em 28/11/2026 foi ajustada a variável do piloto RAW no serviço de expansão. O Railway aplicou a mesma imagem do deployment anterior. No deployment `9a220417-935c-4d5e-88d2-c5c1ec0ce2a8` do worker e no `febf7dbd-9441-4d5c-b2b5-ce7cb5b9f67c` da origem, o endpoint `/info` retornou 200. Uma consulta de leitura com o estado da mesma sessão do escopo 7 resolveu `INSTITUTIONS/aurora-sintetica` nas duas instâncias. A busca por “horário de atendimento” retornou os mesmos dez resultados na mesma ordem. Ambas rejeitaram uma busca direcionada a outra instituição. O teste exercitou a navegação e a busca com um snapshot já existente.

A variável de leitura institucional aceita uma lista de escopos (por exemplo, `2,7`). Use o mesmo valor na origem e na expansão. Na árvore `COMPANIES/<empresa>/INSTITUTIONS/<instituição>/<produto>/`, a navegação institucional parte da instituição após identificar um produto compatível e único. A FAQ pública tem configuração própria.

## Ensaio local reproduzível

Com PostgreSQL e Redis descartáveis, configure `OSS_REDIS_TEST_DATABASE_URL` e `OSS_REDIS_TEST_URL`. Execute `python -m pytest -q tests/unit_tests/test_shared_worker_storage.py tests/integration_tests/test_shared_worker_storage.py`.

O ensaio usa três serviços Uvicorn com um executor cada e um provedor HTTP sintético restrito ao loopback. Ele mantém o executor da origem ocupado em uma carteira e inicia pelo mesmo endpoint mais dois turnos de outra carteira. Somente quando as três chamadas estão simultaneamente no modelo ele libera a resposta. Os três streams precisam entregar o conteúdo esperado e exatamente uma chamada ao modelo por turno. O teste também mantém clientes de leitura ativos em dois discos independentes durante a publicação de outra release e a edição de ferramentas e fixture. Confere os dados fixados na sessão anterior, a nova política de habilitação e a rejeição da reutilização da sessão por outra carteira. O teste de fila valida que os aliases e UUIDs de RAW e administração ficam disponíveis para a origem.

## Ordem dos checkpoints

A partir da versão 0.21.1, o primeiro INSERT de cada checkpoint recebe uma posição do PostgreSQL. Repetir a gravação do mesmo ID conserva a posição original. A ordenação vale para o estado atual, para o histórico com filtro ou cursor e para a retomada de uma conversa em outra réplica. Informar um ID explicitamente permite retomar um ramo anterior. A admissão da fila e o bloqueio por thread serializam os turnos de uma conversa.

O primeiro startup do serviço com volume instala uma sequência e duas colunas opcionais. A alteração de catálogo tem tempo de espera de três segundos pelo bloqueio. O índice é criado com `CREATE INDEX CONCURRENTLY` em uma etapa separada. Nos startups seguintes, o índice válido sinaliza que a migração já terminou. O worker só verifica o esquema. Implante primeiro o serviço com volume, valide a prontidão e depois atualize o serviço de execução. Use o mesmo código nos dois. Em caso de rollback de aplicação, preserve as colunas e o índice. A versão anterior volta a escolher o checkpoint atual pelo UUID.

Registros anteriores conservam a ordem por UUID quando ela respeita a origem de cada checkpoint. Se um pai antigo tem UUID maior que o de um filho, o migrador calcula uma ordem compatível com os vínculos dessa thread e desse namespace. Apenas os registros que precisam mudar de posição recebem um valor técnico em `legacy_order_id`. Os IDs, referências ao pai, mensagens, metadados do grafo e ramificações são preservados. Quando há vários ramos antigos com cronologia ambígua, os UUIDs desempatarão os nós já alcançáveis. Uma sequência recupera a ordem real de gravação somente a partir de sua implantação.

Para reproduzir o desvio, forneça `OSS_CHECKPOINT_ORDER_TEST_DATABASE_URL` apontando para um PostgreSQL descartável e vazio e execute `python -m pytest -q tests/integration_tests/test_causal_checkpoint_order.py`. O teste força inversões nos identificadores antes e depois da migração, alterna conexões para a execução, cria uma ramificação e valida a leitura de estado, o histórico e a continuação.
