# Rampa de capacidade e expansão automática do Runtime

Em 28/11/2026, a consulta de metadados no Railway encontrou uma instância fixa da origem (`f821f962`, SUCCESS, suspensão desabilitada) e uma instância do serviço privado de expansão (`e766622a`, SLEEPING, suspensão habilitada). A conferência hospedada foi somente de leitura. O teste de carga usou processos locais, em bancos descartáveis.

A fila PostgreSQL do Runtime é compartilhada entre carteiras. A origem consulta a fila das conversas a cada segundo. Se o turno mais antigo estiver aguardando há pelo menos 350 ms, a origem solicita capacidade por 90 s na rede privada. O supervisor inicia um processo com quatro executores além dos quatro na origem. No laboratório são usados estes mesmos componentes, o serviço de armazenamento privado e o contrato HTTP autenticado. O nome privado do supervisor resolve em loopback apenas no processo descartável do ensaio. No Railway, acordar um contêiner suspenso pode acrescentar latência. No laboratório, o supervisor começa disponível e só o processo de execução adicional precisa iniciar. [Implementação](../../src/simple_agent/burst_capacity.py) · [Operação, aquecimento e limites](../runtime-capacity-operations.md)

## Medições

A rampa direta usa uma chamada sintética ao modelo de 1 s por turno, duas carteiras, metade aproximada da amostra em chat SSE e metade no endpoint de resposta completa utilizado pelo WhatsApp. Cada resposta e seu conteúdo final são conferidos no banco. As porcentagens consideram os turnos válidos dentro de 3 s entre todos os turnos previstos no patamar. Para o chat o primeiro texto chega aproximadamente na metade da inferência do modelo simulado. O teste do endpoint de resposta completa termina quando o Runtime devolve o resultado. O relógio do teste é monotônico. As transições de entrada e tomada do trabalho usam eventos de commit PostgreSQL.

Cada rodada abaixo começou com o supervisor em espera. Dentro de uma rodada, os patamares foram realizados em sequência, com novas conversas. O trabalho já terminou antes do patamar seguinte, e uma concessão de capacidade ainda vigente pode continuar durante o próximo patamar. O laboratório dispõe de 12 CPUs lógicas no WSL2 (Intel Core 7 150U, 7,75 GiB de memória disponibilizada ao Linux), Python 3.12.3, PostgreSQL 17.10 e Redis 8.6.3. As execuções compartilham o host com outros processos. A capacidade medida depende da duração do patamar, do estado inicial e da duração do modelo.

As quatro rodadas diretas realizaram 1570 turnos. Todos devolveram a resposta esperada para sua carteira e sessão, tiveram exatamente uma chamada ao provedor e terminaram com sucesso no banco. [Dados agregados por rodada](rampa-expansao-runtime-2026-11-28.json)

### Frequência crescente

Patamares de 20 segundos, começando em 2 mensagens/s.

| Entradas | Pico de turnos na fila | Chat até 3 s | Espera do WhatsApp até 3 s | p95 chat | p95 espera |
|---:|---:|---:|---:|---:|---:|
| 2,0/s | 1 | 100,0% | 100,0% | 0,675 s | 1,306 s |
| 4,0/s | 3 | 100,0% | 100,0% | 1,433 s | 2,028 s |
| 6,0/s | 1 | 100,0% | 100,0% | 0,742 s | 1,388 s |
| 8,0/s | 35 | 51,25% | 48,75% | 7,238 s | 7,403 s |
| 10,0/s | 92 | 15,0% | 14,0% | 19,664 s | 19,848 s |

Primeira observação de uma espera elegível de pelo menos 350 ms até o primeiro aceite de expansão: 2,721 s. Do aceite ao primeiro turno efetivamente assumido pela instância adicional: 3,039 s.

Segunda rodada com patamares de 30 segundos, já começando em 4 mensagens/s. O primeiro turno da origem foi assumido 37 ms após a primeira entrada registrada nesse patamar. A instância adicional assumiu seu primeiro turno aos 13,201 s. Já aquecida, ela pegou trabalho aos 35 ms do primeiro registro do patamar de 7 mensagens/s.

| Entradas | Pico de turnos na fila | Chat até 3 s | Espera do WhatsApp até 3 s | p95 chat | p95 espera |
|---:|---:|---:|---:|---:|---:|
| 4,0/s | 15 | 71,19% | 80,33% | 4,855 s | 4,053 s |
| 6,0/s | 9 | 100,0% | 79,12% | 2,495 s | 3,659 s |
| 7,0/s | 9 | 100,0% | 93,4% | 1,741 s | 3,073 s |
| 8,0/s | 92 | 19,33% | 20,66% | 27,622 s | 27,231 s |

Primeira observação de uma espera elegível de pelo menos 350 ms até o primeiro aceite de expansão: 2,813 s. Do aceite ao primeiro turno efetivamente assumido pela instância adicional: 9,063 s.

Os patamares de 4/s e 6/s que atingiram a meta na primeira rodada não a repetiram nos dois canais na segunda. No patamar de 7/s, o endpoint de espera ficou em 93,4%. Em 8/s, houve acúmulo da fila nas duas rodadas. As duas rodadas têm carga inicial e duração diferentes e não estabelecem um teto de produção.

### Chegadas simultâneas

Todos os pedidos de cada patamar foram liberados juntos pelo gerador. A oferta de oito pedidos simultâneos atingiu a meta tanto na primeira rodada como na repetição que já começou com oito. Ao subir para 12, o endpoint de espera cumpriu 3 s em quatro de sete respostas nas duas rodadas. Nessas primeiras ondas, parte das vagas adicionais ainda estava iniciando.

| Entradas | Pico de turnos na fila | Chat até 3 s | Espera do WhatsApp até 3 s | p95 chat | p95 espera |
|---:|---:|---:|---:|---:|---:|
| 4 simultâneas | 0 | 100,0% | 100,0% | 0,812 s | 1,61 s |
| 8 simultâneas | 4 | 100,0% | 100,0% | 2,052 s | 2,921 s |
| 12 simultâneas | 8 | 80,0% | 57,14% | 3,031 s | 3,913 s |
| 16 simultâneas | 8 | 100,0% | 66,67% | 2,403 s | 3,193 s |
| 20 simultâneas | 12 | 88,89% | 54,55% | 3,171 s | 3,954 s |
| 24 simultâneas | 16 | 72,73% | 53,85% | 3,823 s | 4,754 s |
| 32 simultâneas | 24 | 40,0% | 23,53% | 5,912 s | 7,201 s |
| 48 simultâneas | 40 | 30,43% | 16,0% | 8,083 s | 9,54 s |

Primeira observação de uma espera elegível de pelo menos 350 ms até o primeiro aceite de expansão: 0,762 s. Do aceite ao primeiro turno efetivamente assumido pela instância adicional: 3,989 s.

A repetição independente de 8/12/16/20 confirmou o resultado na fronteira de 8 e 12. A origem começou aos 98 ms do primeiro registro da onda de oito e assumiu todos os seus turnos. Na onda de 12, a origem começou aos 90 ms e o adicional começou aos 1,482 s. Os corpos das 12 requisições saíram do cliente em 17 ms. A atribuição ao serviço vem de `executor_service` em cada execução durável.

### Interpretação para campanha

O tempo de expansão variou mesmo com a aplicação do supervisor já disponível. Os 350 ms da configuração são o limiar de idade da fila verificado na amostragem de um segundo. A primeira observação no laboratório pode ocorrer durante um pico transitório que já passou no ciclo do monitor. A solicitação HTTP aceita, a declaração de prontidão do supervisor e o primeiro turno efetivamente assumido são eventos distintos. Para campanha agendada, a origem dispõe de aquecimento antecipado do serviço privado.

## Jornadas completas com o Gateway e o navegador

Depois de concluir o [ensaio misto de uma hora](jornadas-canais-2026-11-28.md), repetimos a carga com os inícios das jornadas liberados juntos, cada onda em um banco novo e com o serviço adicional em espera. Foram quatro ondas, de 2, 4, 8 e 16 conversas. Todas as 120 respostas foram confirmadas, os 100 recibos simulados foram registrados e reconciliados e os cinco resumos PIX do navegador foram conferidos após recarregar a página. Houve 30 acordos simulados em 30 sessões distintas. O Gateway usou quatro vagas em todas as ondas.

| Jornadas iniciadas juntas | Chat até 3 s | WhatsApp simulado até 3 s | Pico pendente Gateway | Pico em fila Runtime | Primeira espera de 350 ms (Gateway / Runtime) |
|---:|---:|---:|---:|---:|---:|
| 2 | 4/4 | 4/4 | 1 | 1 | nenhuma amostra / nenhuma amostra |
| 4 | 4/4 | 4/12 | 3 | 3 | nenhuma amostra / nenhuma amostra |
| 8 | 4/4 | 5/28 | 3 | 2 | 538 ms / 2743 ms |
| 16 | 7/8 | 4/56 | 10 | 2 | 612 ms / 3133 ms |

O controle de duas conversas cumpriu a meta nos dois canais. Com quatro, o chat atendeu 4/4 turnos no prazo e o WhatsApp 4/12. Nesse patamar, o p95 dos turnos WhatsApp com ferramentas ficou entre 3,065 e 3,159 s. A instrumentação, em amostras de aproximadamente 100 ms, não encontrou espera elegível de 350 ms em nenhuma fila. Com oito e 16 conversas, a primeira fila a ultrapassar esse limiar foi a do Gateway. No grupo de 16, seu pico foi de dez mensagens pendentes, contra duas em fila no Runtime, e os quatro executores adicionais participaram de 19 execuções. As 16 entradas geraram 56 turnos no WhatsApp e o p95 do primeiro conteúdo entregue nesse transporte sintético foi de 11,226 s.

Esses grupos pequenos sugerem testar o Gateway com quatro e oito vagas em rajadas equivalentes, anotando também a espera do Runtime e o tempo do modelo. O resultado em quatro conversas justifica medir o custo fixo dos turnos que usam ferramentas antes de atribuir toda a latência à concorrência. O transporte Meta e a LLM são sintéticos. A amostra de duas conversas comprova um caso nessa máquina e com esse perfil de tráfego.

A compilação do Playground foi `AjVpjH92tclqotonlZxRf`. Os arquivos de Runtime foram conferidos pelos mesmos SHA-256 da rodada de uma hora. O arquivo `oss_runtime.py` tinha prefixo `db8a541a` e `checkpoint_order.py`, `545261d0`. Na versão integrada ao Git, há também a verificação da coluna de compatibilidade no início do serviço e uma diferença de formatação. As microrrajadas começaram após o término da medição da hora.

## Reprodução local

Execute com PostgreSQL 17 e Redis disponíveis no PATH, a partir da raiz do Runtime com seu ambiente Python ativo. A porta de loopback 20992 é reservada pelo próprio supervisor enquanto seu processo de execução está ativo. Cada invocação cria banco, fila, chaves efêmeras e dados sintéticos. O caminho de saída deve ser novo.

```sh
PYTHONPATH=src:. python -m scripts.benchmark_burst_ramp --output /tmp/rampa-20s.json
PYTHONPATH=src:. python -m scripts.benchmark_burst_ramp --users 120 180 210 240 --spread 30 --output /tmp/rampa-30s.json
PYTHONPATH=src:. python -m scripts.benchmark_burst_ramp --users 4 8 12 16 20 24 32 48 --spread 0 --output /tmp/rampa-simultanea.json
```

Para reproduzir as quatro ondas integradas, informar os diretórios dos demais serviços com suas dependências e a compilação do Playground que será observada. Cada comando usa banco e fila independentes. O código de saída 2 registra um ensaio íntegro com pelo menos um canal fora da meta.

```sh
for n in 2 4 8 16; do
  PYTHONPATH=src:. python -m scripts.benchmark_channel_journeys.lab \
    --gateway ../zerai-conversation-gateway --channels ../zerai-channel-console \
    --playground ../zerai-portfolio-playground --on-demand-runtime \
    --users "$n" --spread 0 --model-seconds 1 --output "/tmp/onda-$n.json"
done
```
