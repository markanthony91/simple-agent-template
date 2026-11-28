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

## Ativação controlada

1. Confirme as versões existentes no volume com `scripts/audit_replica_storage.py --postgres --scope 7`. A origem precisa conter todos os snapshots referenciados pela carteira que receberá tráfego.
2. Publique primeiro a origem com a chave dedicada. A API pública mantém o endereço atual. Crie o serviço de execução sem domínio público e sem volume, com Redis habilitado e acesso privado à origem. Comece com o UUID do assistente de homologação na lista e uma réplica.
3. Consulte o `/info` privado do serviço de execução. Ele deve indicar `role=worker` e `shared_storage=true`. A leitura do catálogo na origem, o PostgreSQL, o Redis e as threads de execução participam da prontidão.
4. Abra uma conversa, publique uma nova versão na origem e confirme em outra réplica que a thread antiga lê sua versão e que a nova lê a versão publicada. Altere a fixture e a habilitação de uma ferramenta para verificar as leituras mutáveis. Observe a fila, as conexões do banco, o primeiro texto e os erros do provedor antes de aumentar réplicas.
5. Aumente as réplicas apenas no serviço de execução. No retorno à configuração anterior, deixe os turnos concluírem antes de reduzir a contagem até zero. A API com volume segue atendendo a fila.

O trabalhador consulta a fixture da carteira e a habilitação das ferramentas na origem. Um snapshot publicado é lido pelo ID, validado, instalado atomicamente e reutilizado no disco efêmero da réplica. O fechamento desse disco requer apenas nova leitura. Alterações em uma fixture passam a valer para a próxima sessão, conforme a regra de contexto fixado. A credencial interna pode ler o conteúdo publicado e as fixtures das carteiras do serviço. Restrinja seu acesso aos processos confiáveis do Runtime. O endpoint aceita GET em recursos específicos e rejeita a chave da API normal. O serviço de execução expõe somente a prontidão e deixa os grafos de RAW e administração para a origem.

A origem é uma dependência para novas leituras. Se perder acesso à origem, o worker deixa de adquirir trabalho após a checagem de prontidão. Uma execução que já depende de uma leitura pode falhar. Consulte o estado do turno antes de repetir uma operação com efeito externo. A cópia local de snapshots não recupera versões já ausentes no volume. [Auditoria do volume e dos limites de conexão](evidence/aurora-replica-storage-2026-11-28.md)

## Ensaio local reproduzível

Com PostgreSQL e Redis descartáveis, configure `OSS_REDIS_TEST_DATABASE_URL` e `OSS_REDIS_TEST_URL`. Execute `python -m pytest -q tests/unit_tests/test_shared_worker_storage.py tests/integration_tests/test_shared_worker_storage.py`.

O ensaio usa três serviços Uvicorn com um executor cada e um provedor HTTP sintético restrito ao loopback. Ele mantém o executor da origem ocupado em uma carteira e inicia pelo mesmo endpoint mais dois turnos de outra carteira. Somente quando as três chamadas estão simultaneamente no modelo ele libera a resposta. Os três streams precisam entregar o conteúdo esperado e exatamente uma chamada ao modelo por turno. O teste também mantém clientes de leitura ativos em dois discos independentes durante a publicação de outra release e a edição de ferramentas e fixture. Confere os dados fixados na sessão anterior, a nova política de habilitação e a rejeição da reutilização da sessão por outra carteira. O teste de fila valida que os aliases e UUIDs de RAW e administração ficam disponíveis para a origem.
