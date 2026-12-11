# ADR 0001 · Fila durável e Runtime existente

**Estado** — decisão para o desenho e os ensaios, registrada na fase 00.

Usar o Runtime OSS de `simple-agent-template` como base. A origem conserva a API que cria sessões, fixa instruções, disponibiliza snapshots e administra carteiras. Workers sem volume processam os turnos a partir do mesmo PostgreSQL e leem da origem os recursos compartilhados. Os snapshots já instalados no cache da réplica continuam descartáveis.

O PostgreSQL é a fonte durável de cada etapa. A entrada e as partes de resposta do WhatsApp pertencem ao banco do Conversation Gateway. A fila de execução, as sessões e os checkpoints pertencem ao banco do Runtime. O Redis acorda workers e transporta notificações e eventos de streaming. O poll do Runtime continua verificando a fila persistida. A indisponibilidade do Redis pode afetar prontidão e streaming e deve ser ensaiada. [Admissão de runs](https://github.com/markanthony91/simple-agent-template/blob/6e199e3/src/simple_agent/oss_runtime.py#L1016-L1062)

A separação já existe operacionalmente. O próximo ensaio deve reutilizar a origem e um worker privado em homologação sem acesso ao legado. As bases PostgreSQL já existentes serão dimensionadas a partir dos pools, conexões dedicadas, timeouts e recuperação. A fila de campanhas permanece separada. O envio de respostas do WhatsApp continua vinculado às partes persistidas do Conversation Gateway. [Workers sem volume](../worker-replicas.md) · [Estado da entrega](https://github.com/markanthony91/zerai-conversation-gateway/blob/290de1f/src/store.js#L328-L395)

Um broker adicional criaria outro ponto de confirmação e reconciliação. Replicar a origem com o volume montado conflita com a configuração suportada pela Railway. A disponibilidade da origem continua sendo um risco, inclusive com workers ativos, porque eles verificam catálogo, fixtures e snapshots por meio dela. A adoção de um armazenamento compartilhado diferente depende da evidência de que a origem limita disponibilidade ou capacidade. [Restrição de volumes](https://docs.railway.com/volumes/reference#caveats)
