# Escala do atendimento por chat web e WhatsApp

[Ensaio de uma hora, 1.000 conversas, medição no navegador e recuperação do WhatsApp](escala-sustentada-2026-11-28.md)

[Jornadas com navegador, recibos do Canais e Gateway](jornadas-canais-2026-11-28.md)

[Rampa de capacidade e despertar automático da segunda instância](rampa-expansao-runtime-2026-11-28.md)

## Estado conferido em 28/11/2026 às 12h41 de Brasília

| Componente do projeto agent-runtime-console | Configuração em uso no ambiente Railway production | Evidência |
|---|---|---|
| Runtime novo, origem de homologação | 4 executores compartilhados pelas carteiras. API e volume na origem. Fila justa habilitada | `5df3c8b7`, SUCCESS |
| Runtime novo, serviço de expansão | Mais 4 executores, somente conversação. Uma cópia privada com Serverless habilitado. O Railway registrava SLEEPING na conferência | `7acf1fef`, código do Runtime 0.21.0 |
| Gateway de conversas WhatsApp | 1 processo e 4 vagas para contatos independentes. Migração 007 aplicada. Janela de cinco minutos sem entradas às 12h41 | `7aa1f2d5`, SUCCESS, versão 0.8.0 |

Quando os dois serviços de execução estão prontos, há até oito respostas em processamento no Runtime. Carteiras que entram nesse Runtime compartilham as vagas. A quantidade de sessões abertas, de pessoas por hora e de respostas simultaneamente em processamento são medidas diferentes. O comportamento do legado e do dispatcher de campanhas está fora dessa contagem. A suspensão registrada para a expansão confirma que o contêiner voltou a dormir. O custo faturado não foi medido. [Publicação e teste hospedado](https://github.com/markanthony91/simple-agent-template/pull/94#issuecomment-7241525518) · [Publicação do gateway](https://github.com/markanthony91/zerai-conversation-gateway/pull/11#issuecomment-7241525890)

## O que foi entregue

- PostgreSQL mantém a fila durável, as sessões e o estado dos turnos. Redis sinaliza trabalho e eventos do streaming. A admissão preserva a ordem dentro de cada conversa. Na disputa por uma vaga, o agendador considera as execuções por canal e carteira. A perda de um executor produz um estado consultável e impede repetição automática de efeitos externos incertos. A retomada por ID foi exercitada na API. A retomada do navegador depende de o cliente receber e conservar esse ID. [Fila, perda de processo e retomada](aurora-runtime-capacity.md)
- A segunda instância consulta a origem para carregar a versão do conhecimento fixada na sessão, a configuração das ferramentas e as fichas. No escopo 7, a origem conferiu sete versões referenciadas. A réplica conferiu os hashes de seis versões com leitura efetiva em 193 recibos. As ausências históricas encontradas na auditoria geral do volume continuam registradas à parte. [Arquitetura das réplicas](../worker-replicas.md) · [Auditoria de armazenamento e orçamento PostgreSQL](aurora-replica-storage-2026-11-28.md)
- A origem verifica a fila a cada segundo e solicita expansão quando o turno elegível mais antigo espera pelo menos 350 ms. É possível aquecer a segunda instância antes da campanha por 1 a 60 minutos. Ela conclui o trabalho em andamento e volta ao repouso. Essa política está configurada para uma única cópia adicional. [Comando de campanha, configuração e rollback](../runtime-capacity-operations.md)
- O gateway recebe o evento do Canais, usa claims no próprio PostgreSQL, preserva a ordem por contato/conversa, espera a resposta final validada e envia as partes pela ordem. Sua métrica administrativa expõe espera elegível e primeiro aceite. Sua concorrência é independente do controle de expansão do Runtime. [Operação e limites do gateway](https://github.com/markanthony91/zerai-conversation-gateway/blob/main/docs/capacidade-whatsapp.md)

## Carga validada e alcance dos números

| Percurso | Carga | Resultado na meta de 3 segundos |
|---|---|---|
| Playground → Runtime → Gemini → primeiro texto SSE, ambiente hospedado | 8 saudações simultâneas na Aurora, começando com a expansão em espera | 8 concluídas, 4/8 em até 3 s. Primeiro texto p95 4,929 s |
| Mesmo percurso com a expansão pronta | 8 saudações simultâneas, pico de 8 execuções em 2 serviços | 8/8 em até 3 s. Primeiro texto p95 2,791 s, máximo 2,884 s |
| API do Runtime local, 2 × 4 executores, modelo sintético de 2 s | 1.000 entradas distribuídas em 400 s, 100 web e 900 WhatsApp | 1.000/1.000 dentro da meta. Web p95 1,182 s até o primeiro texto. WhatsApp p95 2,325 s até a resposta completa na API |
| API do Runtime local, 4 × 16, mesmo modelo | 1.000 entradas iniciadas no mesmo segundo | Todas concluídas, 0/1.000 na meta. Web p95 48,423 s e WhatsApp interno p95 112,379 s |
| Gateway local isolado, 4 vagas, Runtime simulado de 1,8 s | 60 contatos em 54,083 s | 60/60 até o primeiro aceite simulado em 3 s. P95 1,866 s |

Os sete cenários de tráfego misto do Runtime totalizaram 4.300 turnos corretos. Os cinco cenários específicos do gateway e os ensaios anteriores com outros tempos de modelo e perfis de usuário têm metodologias próprias. Os percentis de ensaios distintos não devem ser somados. A FAQ real com três consultas OKF e quatro chamadas ao modelo levou 5,159 s até o primeiro texto mesmo sem fila de entrada. [Tráfego misto e dados por rodada](runtime-canais-mistos.md) · [FAQ e rota LLM](aurora-llm-route.md) · [Ensaios anteriores de capacidade](aurora-runtime-capacity.md) · [Ensaios do gateway](https://github.com/markanthony91/zerai-conversation-gateway/pull/11#issuecomment-7241461346)

## Limite operacional e decisão sobre o gateway

Há uma referência positiva de **2,5 mensagens recebidas/s** durante 400 s com modelo simulado e capacidade aquecida. O teto sustentável do percurso completo com Gemini, consultas OKF, ferramentas, navegador e Meta segue em aberto. Como referência de planejamento, a hipótese do EPIC de quatro interações para cada uma de 1.000 pessoas por hora representa 1,11 turnos/s em média. O pico hipotético de quatro vezes essa média seria 4,44 turnos/s. Ambas as taxas dependem do comportamento dos clientes. [Premissas do EPIC](https://trello.com/c/pPbrCKm3)

Manter quatro vagas no gateway é o ponto de partida. Se a quantidade e a idade de contatos elegíveis subirem enquanto a fila do Runtime, o modelo e os aceites da Meta tiverem folga, comparar o gateway com quatro e oito vagas sob a mesma carga. Duas réplicas com quatro vagas também são uma opção para disponibilidade. Homologar duas instâncias reais com o mesmo PostgreSQL, falha durante envio, backoff, recuperação e deduplicação antes de contar essa topologia na capacidade publicada. Se o primeiro aceite vier rápido e a entrega ao telefone atrasar, o gargalo a investigar está depois do gateway. [Configuração do gateway e verificações antes de aumentar](https://github.com/markanthony91/zerai-conversation-gateway/blob/main/docs/deploy.md#whatsapp-worker-concurrency-080)

Para apurar o limite, fixar o alvo em 95% dos primeiros textos web visíveis e primeiras mensagens úteis de WhatsApp entregues em até 3 s, por canal. Medir simultaneamente o primeiro aceite e os callbacks de entrega. Em homologação, elevar gradualmente as mensagens recebidas/s mantendo constante a combinação de saudações, consultas e negociações. Em cada patamar contar timeouts e respostas ausentes, medir fila por etapa, conexões, CPU, memória, chamadas/tokens por turno e erros do provedor. Registrar o maior patamar que passa e o primeiro que falha. Repetir o anterior por uma hora e observar se a fila drena ao final. Para converter a capacidade em tamanho de campanha, medir o percentual de destinatários que responde e a concentração das respostas após o disparo. [Ensaio sustentado pendente](https://trello.com/c/dyRIYqAd)
