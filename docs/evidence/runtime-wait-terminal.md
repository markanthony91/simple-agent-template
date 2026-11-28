# Candidato local para reduzir a espera pelo resultado do Runtime

O WhatsApp chama `/runs/wait` ao preparar a sessão e ao executar o agente. No modo padrão, cada chamada lê o estado durável a cada 250 ms. Um preparo que termina em poucos milissegundos pode aguardar praticamente todo esse intervalo.

O candidato reutiliza a mensagem terminal que o worker publica após o commit. A API confirma a assinatura e consulta a linha do PostgreSQL. Assim, uma conclusão anterior à assinatura e uma repetição com a mesma chave retornam o resultado persistido. A mensagem Redis acorda a consulta. Ela nunca fornece o resultado ou autoriza nova execução.

`OSS_RUNTIME_WAIT_EVENT_CONNECTIONS` controla o pool por processo de API. Zero é o padrão. Com o valor quatro, por exemplo, existem até quatro conexões Redis adicionais, que podem permanecer ociosas no pool até o encerramento. Esperas acima do limite e falhas de conexão usam o polling original. Quando a conexão continua aparentemente saudável mas o sinal terminal se perde, a reconciliação pelo banco acontece em até um segundo. O deadline total permanece de 180 segundos. A assinatura do canal existente também recebe os eventos intermediários do run, portanto tráfego e CPU de Redis merecem medição em um canário com respostas longas.

## Medição local

O microbenchmark usou oito durações iguais em cada modo (15 até 900 ms), PostgreSQL e Redis descartáveis e um relógio monotônico para medir do commit até o retorno do resultado. Houve apenas um run por vez.

| Indicador | Polling de 250 ms | Notificação e conferência SQL |
|---|---:|---:|
| Mediana do commit ao retorno | 108,2 ms | 1,6 ms |
| Máximo em oito amostras | 231,1 ms | 6,3 ms |
| Leituras do resultado no PostgreSQL | 20 | 16 |
| Pico de conexões ao Redis, incluindo publicador | 1 | 2 |

A melhoria observada corresponde apenas ao intervalo após a conclusão. O experimento isolou essa etapa e não fez chamadas à Meta, ao modelo real ou a carteiras hospedadas. Para repetir, use as variáveis de conexão de teste `OSS_REDIS_TEST_DATABASE_URL` e `OSS_REDIS_TEST_URL` com PostgreSQL e Redis locais e os diretórios locais do Runtime. O script usa uma tabela temporária.

```bash
python scripts/benchmark_wait_completion.py
pytest tests/unit_tests/test_wait_terminal_event.py tests/integration_tests/test_oss_redis_queue.py
```

Foram aprovados nove casos, incluindo corrida da conclusão anterior à assinatura, sinal perdido, queda da conexão, resposta durável após notificação e quatro pedidos concorrentes com a mesma chave. O teste de integração exercita os dois modos com PostgreSQL e Redis reais.
