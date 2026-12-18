# Fase 1 de escala horizontal do chat · 17/12/2026

O Runtime local concluiu 1.440 turnos web válidos nos escopos sintéticos 2 e 5. A fila diminuiu ao ampliar de quatro para doze vagas. A prova cobre cargas curtas. A capacidade de 300 clientes ativos em produção continua em aberto.

## Como ler o ensaio

Uma origem HTTP com quatro executores atende todas as entradas. Cada processo adicional executa quatro tarefas em paralelo, usa diretório próprio e acessa o armazenamento pela origem. O teste verifica em /info se o processo é worker com shared_storage ativo. Todos os processos usam o código da mesma revisão local do Runtime, com base em 938b44f. Usamos PostgreSQL e Redis descartáveis, expansão manual e um simulador de modelo em loopback. Cada etapa termina antes da seguinte. A retirada das réplicas ocorre sem fila pendente. Não há imagem Docker publicada por este ensaio.

Cada p95 indica o tempo em que 95% dos turnos alcançaram a etapa. As durações de fila, primeiro texto e fim são medidas separadamente em segundos. A vazão inclui o tempo de esvaziamento da fila. As conexões são picos amostrados no PostgreSQL local, incluindo observadores. A distribuição lista origem, primeiro e segundo worker nessa ordem.

## Uma mensagem por conversa

300 sessões preparadas por etapa. Chegadas distribuídas em 30 segundos, modelo simulado de 1 segundo. O sistema recebeu uma carga programada de 10 turnos por segundo. Houve uma passagem por configuração e uma repetição com a origem sozinha.

| Vagas | Turnos por processo | Pico na fila | Fila p95 | Texto p95 | Fim p95 | Turnos/s | Conexões |
|---|---|---:|---:|---:|---:|---:|---:|
| 4 | 300 | 198 | 53,353 | 53,943 | 54,593 | 3,43 | 17 |
| 8 | 154 / 146 | 96 | 13,586 | 14,305 | 14,909 | 6,61 | 28 |
| 12 | 103 / 98 / 99 | 5 | 0,468 | 1,142 | 1,746 | 9,50 | 38 |
| 4 após retirada | 300 | 194 | 51,197 | 51,771 | 52,353 | 3,53 | 17 |

Com doze vagas as 300 respostas começaram em até três segundos. O pico de fluxos aceitos ainda abertos foi 18 nessa configuração. Este teste não representa 300 mensagens enviadas ao mesmo instante. Os totais de serviços e chamadas foram conferidos também no arquivo de resultados da primeira rodada.

## Duas mensagens por conversa

30 sessões por etapa, 60 mensagens programadas em 20 segundos. A próxima mensagem da mesma pessoa aguarda a conclusão da anterior. Com quatro vagas esse comportamento atrasou a entrada em cerca de cinco segundos no p95. O atraso de 3,19 segundos é um parâmetro de simulação inspirado no processamento médio histórico do turno completo. Não é uma medição do provedor.

| Vagas | Turnos por processo | Trocas de processo | Fila p95 | Texto p95 | Fim p95 | Turnos/s | Conexões |
|---|---|---:|---:|---:|---:|---:|---:|
| 4 | 60 | 0 | 22,248 | 23,882 | 25,564 | 1,20 | 12 |
| 8 | 29 / 31 | 15 | 4,561 | 6,261 | 7,944 | 2,16 | 19 |
| 12 | 20 / 20 / 20 | 25 | 0,130 | 1,837 | 3,528 | 2,60 | 29 |
| 4 após retirada | 60 | 0 | 22,071 | 23,722 | 25,392 | 1,20 | 12 |

O simulador exigiu que a mensagem anterior estivesse na mesma conversa e na ordem esperada. Os marcadores de carteira, a classificação persistida da fila, o resultado no banco e o texto recebido foram verificados. Foram 40 trocas entre processos sem perda observada do turno anterior.

## Verificações independentes da carga

- Duas réplicas consultaram o catálogo, as ferramentas e versões locais das políticas. A mudança de três para quatro parcelas no escopo 2 e de seis para sete no escopo 5 valeu nas novas sessões. As antigas mantiveram seus limites.
- Em cada escopo, um processo foi encerrado depois da gravação do acordo no PostgreSQL e antes de devolver a resposta. Repetir o aceite recuperou o mesmo pagamento. Houve um acordo, um pagamento simulado e nenhum envio espontâneo por caso. O classificador do escopo 5 retornou aceite simulado.
- A regressão separada de envio usa um provedor simulado e verifica a repetição após aceite do e-mail. A falha durante o fechamento foi exercitada em subprocesso, fora da rodada de tráfego. O teste não valida entrega externa.

## Reproduzir

Usar o ambiente Python de testes do projeto com PostgreSQL e Redis no PATH, usuário sem privilégios de root e caminhos de saída novos. O script encerra os serviços descartáveis ao sair.

```bash
export PYTHONPATH=src:.:tests/unit_tests
python -m scripts.benchmark_worker_scale --users 300 --arrivals 300 --spread 30 --model-seconds 1 --output /tmp/escala-300.json
python -m scripts.benchmark_worker_scale --users 30 --arrivals 60 --spread 20 --model-seconds 3.19 --output /tmp/escala-dialogos.json
python -m pytest -q tests/unit_tests/test_worker_scale.py tests/unit_tests/test_benchmark_oss_capacity.py
```

Para as regressões de integração, usar apenas PostgreSQL e Redis descartáveis com as variáveis de teste do projeto. Exercitar test_shared_worker_storage.py, test_postgres_payment_replay.py e test_oss_parallel_ownership.py.

## Antes do piloto

1. Conferir a mesma imagem na origem e na expansão do Railway. O levantamento anterior indicava revisões diferentes. Testar a retomada do serviço em repouso.
2. Repetir três janelas de dez minutos por configuração, com distribuição realista de demora, picos, perda de réplica sob carga, memória e conexões. Medir com o modelo contratado em ambiente autorizado.
3. Verificar o limite de entrada por credencial e os limites do provedor. A meta de uma mensagem a cada 30 segundos por 300 pessoas equivale a 600 mensagens por minuto. A referência anterior do Playground era 300 por credencial. O ensaio local entra diretamente no Runtime.
4. Manter a retirada de workers como opção de retorno. Validar fila, histórico e duplicidade antes de ativar expansão automática. Esta rodada não alterou o Railway.

[Épico de escala](https://trello.com/c/AAOCEOqx)
