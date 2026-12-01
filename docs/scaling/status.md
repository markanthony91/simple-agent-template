# Escala horizontal da Zerai

A meta é manter 1.000 conversas WhatsApp ativas por 30 minutos com uma mensagem por pessoa a cada 30 segundos em média. Isso equivale a aproximadamente 33,33 mensagens por segundo. A meta anterior de 1.000 atendimentos por hora permanece como referência histórica. Os dois perfis têm cadências diferentes.

| Fase | Estado | Condição para avançar |
| --- | --- | --- |
| 00 · Auditoria e baseline | PASS em 01/12/2026 | [Relatório da fase 00](fase-00.md) |
| 01 · Desacoplar do legado | PASS em homologação local em 01/12/2026 | [Relatório da fase 01](fase-01.md). Chat do escopo 1 ativo. Backup atual e autorização são pré-requisitos para retirar o legado. |
| 02 · Sessões e checkpoints | PASS em homologação local em 01/12/2026 | [Relatório da fase 02](fase-02.md). Continuidade entre workers, conflito de versão e restauração comprovados. |
| 03 · Fila e recuperação | PASS em homologação local em 01/12/2026 | [Relatório da fase 03](fase-03.md). Queda de worker, retry e deduplicação validados. Gateway 0.9.1 em PR. |
| 04 · Concorrência e efeitos | PASS em homologação local em 01/12/2026 | [Relatório da fase 04](fase-04.md). Grupo de 10 mensagens, 100 conversas independentes e pausa por API validados. |
| 05 · API e pool de workers | PASS em homologação local em 01/12/2026 | [Relatório da fase 05](fase-05.md). Admissão HTTP 202, limite por carteira, dois workers, restart e drain validados. |
| 06 · Réplicas Railway | PASS no Runtime sintético em 01/12/2026. Verificação parcial nos dispatchers | Duas réplicas hospedadas aumentaram throughput em 1,94×. A redução em curso preservou 36/36 turnos. Quatro e oito avaliadas localmente. Claim do endpoint remoto do Dispatch Worker ainda pendente. [Relatório da fase 06](fase-06.md) |
| 07 · Observabilidade e quotas | Aguardando fase 06 | Correlação ponta a ponta, limites de fornecedores e recuperação de dependências. |
| 08 · Carga e certificação | Aguardando fase 07 | Sustentar 33,33 msg/s por 30 minutos e reconciliar ingressos, respostas e efeitos. |
| 09 · Migração progressiva | Aguardando fase 08 | Backup restaurável, rollout com rollback testado e autorização específica. |

O benchmark reutilizável sustentou 3,5 msg/s durante uma hora com 1.000 conversas pré-abertas, duas réplicas locais e modelo sintético. O ensaio de certificação ainda está pendente. [Evidências de 28/11](../evidence/escala-sustentada-2026-11-28.md)

Acompanhe a execução pelo [épico de capacidade](https://trello.com/c/pPbrCKm3). O roadmap determina uma autorização por fase. Réplicas, rotas reais, dados e retirada do legado têm aprovação separada.
