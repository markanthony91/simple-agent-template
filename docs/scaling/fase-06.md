# Fase 06 · Réplicas do Runtime no Railway

## Escopo

O ensaio usa [um projeto descartável no Railway](https://railway.com/project/918b9c21-4d05-4b5f-8b3f-d9e959c2a7a3) com API, workers, PostgreSQL 17 e Redis 8 em rede privada. O projeto tem um ambiente padrão chamado `production`, isolado do projeto `agent-runtime-console`. O modelo responde com marcadores sintéticos e recebe metade das solicitações pelo contrato de streaming web e metade pelo contrato de resposta final usado pelo WhatsApp. O teste no Runtime usa esses contratos sem acionar o Gateway ou a Meta. O Chat 1 permaneceu na rota existente.

O limite configurado do ensaio foi de duas réplicas hospedadas por serviço. A API aceita os turnos e continua executando grafos administrativos. Cada réplica de worker tem dois slots de chat e consulta a API de origem para leitura do catálogo. As réplicas de worker ficaram sem domínio público, sem volume anexado e com suspensão desligada. A fila e os checkpoints são compartilhados, e a resposta pode ser acompanhada pela API independente de qual worker pegou o turno. A escala aqui é manual. O roadmap trata automação de escala após validar a escala manual.

## Resultado hospedado

Ensaios em 01/12/2026, região `us-east4-eqdc4a`, commit `323436a44f543583d71b9e8c5ea8544cf4694725`. Foram 48 turnos em rajada por rodada, com o mesmo modelo sintético de 0,5 s e a mesma API. A leitura direta de `/info` pela rede privada conferiu PostgreSQL, Redis e o papel administrativo da API.

| Réplicas de worker | Turnos concluídos | Turnos/s | p95 fila | p95 primeiro texto útil | Pico de conexões de cliente PostgreSQL | CPU do pool | RAM do pool |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 48/48 | 2,17 | 20,229 s | 21,270 s | 17 | 0,215 vCPU | 0,221 GB |
| 2 | 48/48 | 4,20 | 9,889 s | 11,055 s | 24 | 0,624 vCPU | 0,481 GB |

Duas réplicas entregaram 1,94× o throughput. Elas concluíram 24 turnos cada, com 48 runs únicos, 48 chamadas ao modelo e zero erros. O pico no banco ficou em 24 de 120 conexões disponíveis na configuração do laboratório. A rajada ainda ficou acima da meta de p95 de 3 s. O ensaio dura segundos. A meta de 33,33 mensagens/s por 30 minutos depende de certificação separada.

CPU e RAM são amostras agregadas de 30 s do serviço de workers, às 13:07:00 UTC e 13:08:00 UTC. Elas podem abranger transição e tempo ocioso. A diferença equivale a cerca de US$ 0,015/h para o pool se o consumo desses intervalos se mantivesse. Essa conta exclui API, banco, rede e plano e não representa cobrança apurada. [Preços por consumo](https://docs.railway.com/pricing/plans)

**Redução em curso.** Com dois executores ocupados e quatro turnos já em andamento, a escala configurada mudou de dois para um às 13:08:20 UTC. Concluíram-se 36/36 turnos, com 36 runs únicos e 36 chamadas ao modelo. As duas identidades anteriores concluíram 16 cada e a substituta concluiu quatro. Três identidades apareceram ao longo da troca de deployment. Esse comportamento deve ser considerado caso o limite operacional inclua a sobreposição temporária durante o drain. Ao final havia uma réplica configurada e o deployment estava saudável.

**Readiness.** O probe gerenciado falhava com o bind IPv6 padrão do Uvicorn, embora `/info` respondesse dentro da API e pela rede privada. A rodada diagnóstica usou essa leitura direta. A revisão `a81777732d98c9e7c88f022152deeff7160990b9` habilitou IPv4 e IPv6 no mesmo socket, apenas no laboratório. O Railway aprovou `/info` nos dois serviços privados. A repetição com uma réplica na revisão final concluiu 48/48, com 2,14 turnos/s. [Rede privada](https://docs.railway.com/networking/private-networking/how-it-works) · [Healthchecks](https://docs.railway.com/deployments/healthchecks)

## Quatro e oito réplicas locais

48 sessões pré-abertas, dois escopos sintéticos, um turno por sessão, chegadas em rajada e modelo com atraso nominal de 0,5 s. O benchmark local usa réplicas combinadas de API e execução. São duas execuções independentes por tamanho, com resultados semelhantes.

| Réplicas locais | Turnos concluídos | Turnos/s | p95 fila | p95 primeiro texto útil | Pico de conexões de cliente PostgreSQL | CPU do ensaio | Maior RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 48/48 | 11,76 | 3,058 s | 3,828 s | 47 | 15,08 s | 141 MiB |
| 8 | 48/48 | 19,76 | 1,384 s | 2,205 s | 70 | 24,80 s | 141 MiB |

CPU é o total de usuário + sistema do comando medido com GNU `time`, incluindo inicialização local. RSS é o maior valor por processo observado por esse comando. A segunda amostra mostra 1,68× no throughput de quatro para oito, com 23 conexões de cliente adicionais. A primeira amostra teve 1,96×, com 44 e 68 conexões. O pico de conexões inclui API, workers, observação e sessões. A comparação de capacidade entre WSL e Railway exige a mesma topologia e o mesmo perfil de tráfego.

## Dispatchers

- **Outbound Dispatcher** tem duas réplicas configuradas, com polling habilitado na réplica consultada. `/health` informou `synthetic_only` em 01/12/2026. Em PostgreSQL descartável, dois consumidores com identidades diferentes concluíram 40 itens distintos, 20 cada. O mesmo identificador idempotente preservou um único job. O claim usa `FOR UPDATE SKIP LOCKED`, o término verifica a identidade do consumidor e a expiração de lease leva a `unknown`. Passaram 15 testes do serviço. [Claim e lease](https://github.com/markanthony91/zerai-outbound-dispatcher/blob/570194a2fe0fef89c43f898c7c946ede8b5e5ca9/src/store.js)
- **Dispatch Worker** tem duas réplicas configuradas. Uma réplica consultada devolveu `enabled: true` e `state: disabled`. No 0.1.0 isso indica que o poller está habilitado e a operação remota responde `disabled`. Ele repassa `x-worker-id` ao endpoint e lida com 429, autenticação e falha transitória. A aquisição do job pertence ao endpoint remoto. Oito testes passaram. A exclusividade de claim nesse endpoint e o envio real simultâneo ficaram sem prova. [Contrato do poller](https://github.com/markanthony91/zerai-dispatch-worker/blob/3c107ab32d930c2f0c824bb0616f488e87f55164/src/worker.js)

## Reprodução e retorno

1. Vincular apenas o projeto descartável listado acima. Usar quatro serviços vazios com os nomes do [manifesto](phase06-lab/configure.py) e executar `python3 docs/scaling/phase06-lab/configure.py`. O manifesto aceita apenas IDs deste laboratório e gera credenciais novas. Executar uma vez em banco novo. Reexecutar em banco inicializado exige preservar as credenciais existentes.
2. Conectar `lab-db` à imagem `postgres:17`, `lab-cache` a `redis:8` e os dois serviços Runtime à branch `deploy/scaling-phase06-lab` da revisão registrada. Conferir o commit efetivamente implantado. Habilitar a rede privada, manter suspensão desativada, usar readiness `/info` e conferir a ausência de volume nos workers. O ensaio mede uso real de CPU/RAM. O limite disponível da conta é outra métrica.
3. Rodar por SSH na API privada `cd /app && .venv/bin/python -m scripts.railway_scale_lab bench --expect-executors 1`. Ajustar só `runtime-worker` para duas réplicas e repetir com `--expect-executors 2`. Ajustar de volta para uma com runs em curso e verificar estados, execução e logs. Usar os IDs do laboratório ao executar os comandos de escala. [Comando de escala](https://docs.railway.com/cli/scale)
4. Para reproduzir as rodadas locais, usar PostgreSQL e Redis descartáveis, sem acesso externo, e executar `PYTHONPATH=src:. python scripts/benchmark_oss_capacity.py --fair-queue --users 48 --spread 0 --turns 1 --workers 2 --model-seconds 0.5 --whatsapp-percent 50 --replicas N --output /tmp/phase06-N.json` com N igual a quatro ou oito.
5. Para reverter a escala no laboratório, voltar a uma réplica e conferir a fila. Para reverter código, voltar ao último commit testado com a separação da Fase 05. Em um rollout autorizado, restaurar o processamento de chat na origem antes de remover os consumidores dedicados e preservar os contratos SSE e wait, o PostgreSQL e o Redis. [Rollback da Fase 05](fase-05.md)
6. Para encerrar o laboratório descartável, remover os deployments com `railway down` no projeto, ambiente e serviço explícitos. Conferir também deployments em construção e cancelar pelo ID se necessário. Neste projeto, zerar a única região com `railway scale` removeu a configuração regional e gerou um deployment de uma réplica na região padrão. O encerramento exige conferir a ausência de instâncias ativas.
