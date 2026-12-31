# Operação de capacidade do chat

A origem recebe HTTP/SSE e mantém o volume. O serviço privado zerai-runtime-burst usa a mesma imagem e um supervisor que inicia uma cópia do Runtime com quatro executores de conversas. Assim o teto de execução é uma origem e uma cópia adicional por ambiente. O supervisor coloca a cópia em repouso após a concessão de capacidade e o Railway Serverless pode suspender o serviço ocioso. A origem continua sendo dependência para leituras de conhecimento e configurações. [Leitura entre réplicas](worker-replicas.md).

Com OSS_RUNTIME_FAIR_QUEUE_ENABLED=true, cada decisão de fila ocorre em uma transação PostgreSQL curta. A próxima vaga vai ao canal com menos execuções e depois à carteira menos ocupada do canal. Em empate, tem preferência quem recebeu uma vaga há mais tempo. A conversa conserva a ordem de chegada. A carteira vem do contexto cadastrado do Assistant. Em contextos antigos a chave de agrupamento é o próprio Assistant. O canal vem da thread criada pela integração autenticada. RAW e administração têm uma classe própria na origem. O trabalho iniciado segue até terminar. Aumentar a concorrência exige conferir a quota do modelo e as conexões do banco.

A origem mede a espera do turno mais antigo a cada segundo. A partir de 350 ms na fila, pede capacidade adicional na rede privada por 90 s. Renova enquanto há pressão. A cópia em retirada termina os turnos atuais antes de encerrar. O estado standby mostra um supervisor ocioso. O Railway decide quando suspender o contêiner conforme tráfego e configuração. O acionamento automático pode chegar depois do primeiro pico. Para uma campanha, execute o comando abaixo na origem alguns minutos antes e aguarde a confirmação de prontidão. O valor é a janela em minutos (de 1 a 60). Uma nova solicitação pode estender a janela.

```sh
railway ssh -p 511a294c-8d6a-4906-bd26-e8e33011eac5 -e production -s accedeb1-4a8d-455e-a7ed-f4d2d7d92dec '/app/.venv/bin/python -m simple_agent.burst_capacity --minutes 15'
```

Configure uma única instância em cada serviço. No adicional, ative Serverless e use o start command `uvicorn simple_agent.burst_capacity:app --host 0.0.0.0 --port 8080 --no-access-log`. Configure a autenticação privada com RUNTIME_BURST_TOKEN nos dois serviços, separada de RUNTIME_REPLICA_STORAGE_TOKEN. A origem recebe RUNTIME_BURST_URL, e o adicional recebe OSS_RUNTIME_WORKER_ONLY=true e RUNTIME_REPLICA_STORAGE_URL. Ative a fila justa e OSS_RUNTIME_WORKERS=4 nos dois. Para compartilhar todas as vagas entre carteiras, deixe OSS_RUNTIME_PARALLEL_ASSISTANTS vazio. Não copie credenciais administrativas para o adicional.

No PostgreSQL, langgraph.oss_runs registra queue_channel, queue_scope, executor_service, created_at e started_at. Meça a fila e o tempo ao primeiro texto web e ao primeiro aceite WhatsApp separadamente por canal. O aceite pela Meta, o recibo de entrega ao telefone e o primeiro texto visível no navegador representam etapas diferentes. Conte pedidos acima de 3 segundos e sem resposta. As latências de um provedor sintético devem ser identificadas no resultado.

Para desabilitar a expansão, retire RUNTIME_BURST_URL da origem, confirme que o supervisor voltou a standby e aguarde a suspensão. Para retornar à disciplina FIFO anterior, desative OSS_RUNTIME_FAIR_QUEUE_ENABLED em ambos os serviços. Para reativar o piloto antigo, restaure a lista restrita de Assistants. A migração de fila é aditiva. Mantenha o volume e as referências históricas durante rollback.

O gateway pode repetir um POST em `/threads/{id}/runs/wait` enviando a mesma
`Idempotency-Key` (UUID) após conferir `idempotent_runs_wait: true` em
`GET /info`. Essa capacidade usa a fila PostgreSQL. A mesma thread, Assistant
e entrada retornam o resultado da execução original, inclusive em pedidos
concorrentes. A reutilização da chave com outro conteúdo, Assistant ou thread
retorna HTTP 409. A garantia depende da retenção do registro em
`langgraph.oss_runs`. Uma execução perdida que terminou em falha continua
exigindo reconciliação das ferramentas antes de qualquer nova execução.

## Recuperação da leitura da conversa

No GET /threads/{thread_id}, uma falha operacional do PostgreSQL devolve
HTTP 503 com o código dependency_unavailable. O Runtime não repete a leitura
automaticamente. O cliente pode fazer nova leitura da mesma conversa após a
recuperação de /info. A leitura de um identificador inexistente continua
retornando 404. A verificação de autenticação ocorre antes do acesso ao banco.
Essa resposta não autoriza o reenvio automático de mensagens ou ferramentas.
