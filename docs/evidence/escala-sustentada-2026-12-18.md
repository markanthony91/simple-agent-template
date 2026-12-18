# Escala do chat em laboratório · 18/12/2026

[Ensaio curto de 17/12](escala-horizontal-local-2026-12-17.md) · [Resultados agregados deste ensaio](escala-sustentada-2026-12-18.json)

## Decisão

Ainda não há evidência para liberar 300 pessoas enviando uma mensagem a cada 30 segundos. Com doze vagas, dez chegadas por segundo sustentadas geraram fila mesmo com o modelo de um segundo. Nenhum grupo atingiu 95% de primeiro texto em três segundos nas duas janelas de cinco minutos. A troca de processo preservou o turno anterior nas conversas válidas, mas a interrupção abrupta de uma réplica perdeu os quatro turnos que ela executava.

## Dez minutos de chegadas por configuração

Cada grupo usou 300 sessões web já abertas, metade no escopo sintético 2 e metade no 5. Uma pessoa só enviava o próximo turno depois de concluir o anterior. Foram programados 6, 12 e 20 turnos por pessoa nas respectivas configurações. Os grupos tiveram taxas diferentes, portanto a tabela mede cada cenário e não isola o ganho por réplica.

| Vagas | Meta em turnos/s | Válidos | Envio até o último turno em s | Fim da etapa em s | Vazão em turnos/s | Fila máxima | Pico de conexões PostgreSQL |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 | 3 | 1800/1800 | 599,662 | 600,930 | 3,00 | 10 | 12 |
| 8 | 6 | 3600/3600 | 599,830 | 601,213 | 5,99 | 47 | 27 |
| 12 | 10 | 6000/6000 | 673,077 | 701,107 | 8,56 | 290 | 41 |

| Vagas | Atraso do gerador p95 em s | Fila p95 em s | Texto p95 em s | Fim p95 em s | Na meta em 0–5 min | Na meta em 5–10 min | Sessões em vários processos |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 | 0,002 | 1,348 | 2,161 | 2,813 | 835/901 (92,7%) | 899/899 (100,0%) | 0 |
| 8 | 0,003 | 6,353 | 7,126 | 7,806 | 1073/1800 (59,6%) | 1680/1800 (93,3%) | 300 |
| 12 | 71,051 | 39,675 | 41,058 | 41,879 | 1756/3000 (58,5%) | 0/3000 (0,0%) | 300 |

Os 11.400 turnos programados produziram respostas válidas, com 600 sessões atendidas por mais de um processo. O número de registros no banco, de identificadores aceitos e de chamadas ao simulador coincidiu em cada grupo.

Com doze vagas, as últimas requisições só puderam começar aos 673,077 segundos, pois cada pessoa aguardava a conclusão do turno anterior. O grupo finalizou 101,107 segundos depois do fim da janela programada. A fila atingiu 290 turnos e nenhuma das 3.000 respostas previstas na segunda metade começou em até três segundos.

Durante os dois minutos finais da janela programada, a mediana de CPU por grupo foi de 0,417, 0,981 e 1,793 núcleos equivalentes, na ordem da tabela. As amostras a cada dez segundos contam o gerador, os serviços locais e os processos do banco. A soma de memória residente no JSON pode contar páginas compartilhadas mais de uma vez. Essas amostras parciais não servem para dimensionar memória em produção.

Os arquivos brutos preservam a divisão de 901 e 899 turnos no grupo de quatro vagas. A subtração entre relógios de ponto flutuante classificou o turno na fronteira dos 300 segundos na janela anterior. O script passou a arredondar o deslocamento em microssegundos após esta coleta. O total geral e a decisão por janela permanecem os mesmos.

O tempo de fila foi medido por observador monotônico, entre as notificações de entrada na fila e de captura pelo executor. Os p95 de texto e fim partem da requisição iniciada. Para o indicador de três segundos, a contagem começa no horário programado, incluindo atraso do gerador e falhas no denominador. A meta é de 95% por janela de cinco minutos. A vazão inclui a drenagem. Se a fila crescer, a espera pela mensagem anterior reduz o ritmo de novas requisições. Por isso a taxa programada pode diferir da observada.

## Sensibilidade ao modelo

Com 300 sessões enviando uma mensagem cada em 30 segundos, 12 vagas e 3,19 segundos de demora simulada, os 300 turnos completaram em 105,824 segundos. Apenas 12 de 300 começaram a responder em até três segundos. O pico amostrado da fila foi de 228. Os p95 de fila, texto e fim foram 69,167, 71,455 e 73,113 segundos. O simulador envia a primeira metade da resposta após metade da demora configurada. O parâmetro de 3,19 segundos é uma aproximação inspirada em duração histórica do turno completo. O ensaio não mediu o provedor.

## Perda de processo e retorno controlado

O ensaio de interrupção usou outro banco e 36 sessões com uma mensagem cada em meio segundo. Depois de 12 chamadas ao modelo e 24 turnos enfileirados, o laboratório encerrou à força o segundo worker local, ocupado com quatro turnos. Os demais processos concluíram os 32 turnos restantes, incluindo os 24 da fila. O cliente observou quatro respostas de erro `run_failed` e o banco registrou exatamente quatro `worker_lost`. Houve 36 chamadas e nenhuma repetição.

O Runtime encerra o turno cujo executor perdeu a concessão de execução em `_expire_runs` de `src/simple_agent/oss_runtime.py`. Uma repetição automática pode duplicar uma ação externa já realizada. Antes do piloto, preparar recuperação por estado da operação e chave idempotente. Para retirar capacidade de forma planejada, esvaziar a fila e aguardar o fim dos turnos ativos.

Na retirada planejada, o laboratório percorreu 4, 8, 12 e novamente 4 vagas, esperando o fim de cada etapa antes de mudar de configuração. Os 192 turnos completaram sem erro com duas mensagens por sessão.

## Abrangência e limites

- Cada origem HTTP possui quatro vagas. Os workers adicionais têm quatro vagas cada e usam diretórios próprios. As três instalações temporárias tiveram bancos PostgreSQL, Redis e simuladores independentes, sem credenciais externas, com armazenamento em memória e afinidade por grupos distintos de quatro CPUs lógicas do mesmo WSL. Testes auxiliares com prioridade reduzida compartilharam o conjunto de CPUs do grupo de quatro vagas.
- Oito testes unitários e as verificações do Ruff passaram. A cobertura de linhas do script de escala foi de 96% combinando testes unitários, variação de latência, perda e retirada controlada.
- A fila usa a classificação persistida de carteira e canal. Para cada resposta válida, o teste confronta a carteira, a sequência do histórico entregue ao simulador, a resposta no chat, o registro durável e a contagem de chamadas. Os turnos são sintéticos e curtos. Ferramentas de negócio, negociação, envio externo, dispositivos, canais de entrada e cotas do provedor permanecem fora desta medição.
- O relógio civil do WSL recuou e avançou durante a coleta. Os p95 acima usam relógio monotônico. Os contadores de divergência no JSON servem para diagnosticar essa diferença. O ensaio em memória não mede a durabilidade ou a latência do disco em produção.
- A próxima validação exige repetições em ambiente estável com discos e imagens equivalentes, cotas de entrada verificadas e distribuição de latência realista. Investigar o crescimento da fila em função do histórico, dos acessos ao PostgreSQL e da espera de execução antes de atribuir uma causa. O ensaio não alterou a configuração de nenhum serviço.

## Evidência da sessão anterior

A primeira janela comunicada antes da reinicialização registrava 5.400 turnos válidos a três chegadas por segundo em cada grupo de 4, 8 e 12 vagas, primeiro texto em até três segundos para todos, fim p95 de 1,459, 1,599 e 1,517 segundos e 594 conversas com mais de um processo. A simulação anterior de 3,19 segundos e 300 turnos com 12 vagas informava 4% no prazo, fila p95 de 61,246 segundos e fim p95 de 64,754 segundos.

Esses números sobreviveram em mensagens de acompanhamento. Os arquivos temporários originais dessa rodada e o resultado final da segunda janela não foram recuperados. Não foi localizada uma terceira janela completa. Os valores antigos ficam fora dos totais desta validação. O ensaio curto de 17/12 permanece registrado separadamente.

## Reprodução isolada

Usar o ambiente Python de teste do projeto, PostgreSQL e Redis no PATH e usuário sem privilégios. Ajustar os conjuntos de CPU ao host. Criar um diretório de saída novo e monitorar memória, fila e ocupação do armazenamento. Cada processo usa somente serviços locais descartáveis.

```bash
out=$(mktemp -d)
lab() {
  env -i PATH="$PATH" HOME=/tmp TMPDIR=/dev/shm PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH="$PWD/src:$PWD:$PWD/scripts:$PWD/tests/unit_tests" \
    taskset -c "$1" python -m scripts.benchmark_worker_scale \
    --output "$out/$2.json" "${@:3}"
}
lab 8-11 grupo-12 --slots 12 --users 300 --arrivals 6000 --spread 600 --model-seconds 1 &
lab 4-7 grupo-8 --slots 8 --users 300 --arrivals 3600 --spread 600 --model-seconds 1 &
lab 0-3 grupo-4 --slots 4 --users 300 --arrivals 1800 --spread 600 --model-seconds 1 &
wait
lab 0-3 lento-12 --slots 12 --users 300 --arrivals 300 --spread 30 --model-seconds 3.19
lab 0-3 perda-12 --slots 12 --users 36 --arrivals 36 --spread 0.5 --model-seconds 3.19 --drop-worker
lab 0-3 rampa --users 24 --arrivals 48 --spread 3 --model-seconds 0.4
```
