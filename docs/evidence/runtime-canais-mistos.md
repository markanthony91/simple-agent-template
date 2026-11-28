# Capacidade do Runtime em tráfego misto de chat web e WhatsApp

## Resultados em 28/11/2026

| Fila | Réplicas × executores | Usuários / dispersão | Web p95 | WhatsApp p95 | Web até 3 s | WhatsApp até 3 s | Pico na fila |
|---|---|---|---:|---:|---:|---:|---:|
| FIFO | 1 × 4 | 100 / 40 s | 11,414 s | 13,12 s | 2/10 | 8/90 | 22 |
| Justa | 1 × 4 | 100 / 40 s | 1,845 s | 13,373 s | 10/10 | 9/90 | 22 |
| Justa | 2 × 4 | 100 / 40 s | 1,128 s | 2,313 s | 10/10 | 90/90 | 1 |
| Justa | 4 × 16 | 1000 / 60 s | 9,282 s | 25,821 s | 61/100 | 22/900 | 318 |
| Justa | 4 × 16 | 1000 / 0 s | 48,423 s | 112,379 s | 0/100 | 0/900 | 966 |
| Justa | 2 × 12 | 1000 / 180 s | 1,483 s | 3,578 s | 99/100 | 817/900 | 12 |
| Justa | 2 × 4 | 1000 / 400 s | 1,182 s | 2,325 s | 100/100 | 900/900 | 1 |

Distribuir as mil entradas por 400 s equivale a 2,5 mensagens recebidas por segundo. Com as mesmas duas réplicas de quatro executores da rodada de 100 usuários, o p95 passou de 1,128 s para 1,182 s no web e de 2,313 s para 2,325 s no WhatsApp. Na amostra maior, 100/100 turnos web e 900/900 turnos WhatsApp responderam em até 3 s. A fila p95 foi de 0,053 s e 0,055 s, respectivamente. A taxa mede mensagens recebidas pelo Runtime. Para convertê-la em ritmo de disparo, é preciso conhecer quantos destinatários respondem e quando chegam as respostas.

Todos os turnos chegaram ao provedor sintético uma vez e persistiram a resposta esperada em sua carteira. Na rajada de 1.000, os clientes iniciaram as requisições no mesmo segundo e concluíram a escrita do último corpo em 3,209 s. O pico amostrado foi de 56 execuções simultâneas e 113 conexões PostgreSQL. Em uma leitura durante a rajada, 41 sessões PostgreSQL aguardavam o lock da distribuição justa. A observação identifica contenção naquele instante. Atribuir o tempo total a cada componente exige perfilar também o polling do endpoint de espera e as operações de checkpoint.

[Resultados agregados por rodada](runtime-canais-mistos-2026-11-28.json)

## O que o ensaio mede

O cliente grava o instante imediatamente antes do POST local. Para o chat web, o cronômetro para no primeiro texto do stream SSE. Para o WhatsApp, para quando o cliente recebe a resposta completa pela rota `/threads/{id}/runs/wait` e consegue ler o texto. Esta é a chamada usada pelo gateway depois de preparar a sessão. O teste usa conexões de API diretas a processos Uvicorn e um provedor de modelo local que leva 2 segundos para produzir uma resposta, com o primeiro fragmento na metade. Cada rodada inicia um PostgreSQL e um Redis vazios. O armazenamento em disco das réplicas aponta para a mesma árvore temporária.

Dois assistentes representam carteiras distintas. Há nove usuários de WhatsApp para cada usuário web, distribuídos pelas duas carteiras. Cada thread recebe um único turno, agendado independentemente das respostas anteriores. Todos os resultados conferem o marcador de carteira, a resposta persistida, uma chamada ao modelo por turno e os tempos monotônicos de entrada e saída da fila. Nas rodadas com distribuição habilitada, o teste também confere a carteira e o canal gravados para cada turno na fila do PostgreSQL.

A meta considerada é de até 3 segundos em 95% de todos os turnos por canal. Uma falha conta como descumprimento. O p95 usa a observação na posição `ceil(0,95 × n)`. Com dez conversas de chat web, o p95 é o máximo da amostra. Os testes com mil usuários contêm 100 conversas de chat web e 900 de WhatsApp.

Arquivos JSON registram o hash do Runtime, os tempos da fila, as respostas corretas, os picos de execuções e conexões e a taxa de atendimento da meta. A distribuição dos pedidos pelas réplicas é feita em round-robin pelo gerador local.

## Reprodução

Com o Python do projeto, PostgreSQL e Redis no PATH, usar um arquivo de saída novo em cada rodada. O primeiro comando usa a versão anteriormente publicada (83375f6) com a atualização do benchmark. Os demais usam o candidato com fila justa.

```bash
python scripts/benchmark_oss_capacity.py --replicas 1 --workers 4 --users 100 --turns 1 --spread 40 --whatsapp-percent 90 --model-seconds 2 --output /tmp/misto-fifo.json
python scripts/benchmark_oss_capacity.py --replicas 1 --workers 4 --users 100 --turns 1 --spread 40 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-1x4.json
python scripts/benchmark_oss_capacity.py --replicas 2 --workers 4 --users 100 --turns 1 --spread 40 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-2x4.json
python scripts/benchmark_oss_capacity.py --replicas 4 --workers 16 --users 1000 --turns 1 --spread 60 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-4x16.json
python scripts/benchmark_oss_capacity.py --replicas 4 --workers 16 --users 1000 --turns 1 --spread 0 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-rajada.json
python scripts/benchmark_oss_capacity.py --replicas 2 --workers 12 --users 1000 --turns 1 --spread 180 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-campanha.json
python scripts/benchmark_oss_capacity.py --replicas 2 --workers 4 --users 1000 --turns 1 --spread 400 --whatsapp-percent 90 --model-seconds 2 --fair-queue --output /tmp/misto-limitado.json
```

## Limites de aplicação

Os tempos excluem a tela do navegador, o recebimento do webhook, a fila do gateway WhatsApp, o preparo da sessão e a entrega pela Meta ao aparelho. Chamadas reais de modelo, ferramentas e limites de quota têm latências próprias. Uma rajada libera as mil tarefas sem espaçamento artificial. O tempo até o último corpo enviado e o maior número de entradas por segundo mostram como a rede local e o cliente distribuíram a demanda efetiva.
