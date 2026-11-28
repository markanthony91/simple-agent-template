# FAQ pública no laboratório Aurora

O Runtime pode antecipar uma leitura de conhecimento para perguntas públicas sobre prazo, protocolo ou horário. Ele usa as mesmas permissões de ferramentas, o mesmo índice de busca e o snapshot de OKF já fixado na conversa. Uma leitura é encaminhada ao modelo como dado de ferramenta. O modelo continua com acesso à navegação normal quando a página é insuficiente.

O recurso é opcional. Para homologar a Aurora, configure `OKF_PUBLIC_FAQ_SCOPES=7` onde o grafo executa, inclusive nas réplicas de execução. Para retornar à navegação original, remova o escopo da variável. A lista vazia é o padrão. Uma sessão precisa pertencer ao escopo, ter um snapshot de carteira correspondente e ter permissão de leitura e busca.

A leitura usa no máximo duas páginas curtas de tipo `Knowledge` ou `Reference` com status publicado e vigência atual. Visibilidade ou audiência explícita devem ser públicas. Consultas de conta e negociação seguem a navegação normal. A leitura antecipada é apenas informativa, sem registro de recibo de política nem autorização para transações. O log `OKF_PUBLIC_FAQ_READ` associa escopo, snapshot e hashes de caminho, sem corpo de mensagem.

## Experimento com perguntas repetidas

Em 28/11/2026, três perguntas sintéticas foram repetidas em novas conversas no processo isolado de homologação da Aurora, usando o Assistant v8, o snapshot ativo e Gemini 3 Flash Preview pela ponte real. O tempo começa antes da execução do grafo e termina quando o texto transmitido contém o primeiro fato solicitado. A inicialização compartilhada da rota e a rede entre navegador e portal ficam fora dessa medida.

| Pergunta | Controle | Candidato, rodada 1 | Candidato, rodada 2 | Fonte verificada no candidato |
|---|---:|---:|---:|---|
| Prazo vigente da Consulta Lume | 3,704 s | 1,785 s | 1,627 s | `knowledge/consulta-lume.md`, 45 dias |
| Horário do chat | 4,689 s | 1,126 s | 1,378 s | `atendimento.md`, 24 horas |
| Prazo anterior e atual da Consulta Lume | 1,953 s | 1,582 s | 1,250 s | `knowledge/consulta-lume.md`, anterior 30, atual 45 |

As seis respostas do candidato contiveram os fatos esperados, com uma chamada ao modelo por pergunta. O conteúdo de cada fonte foi observado no pedido efetivamente enviado ao provedor. Na pergunta histórica, a medida considera o primeiro dos dois prazos e a conferência semântica usa a resposta completa. Esta amostra pequena demonstra o mecanismo no laboratório. A capacidade com mil conversas e a latência percebida no portal exigem medição própria.

O roteiro abaixo exercita o código instalado no host. Cada execução faz três perguntas sintéticas, em sessões novas e com as ferramentas limitadas a leituras do OKF. `baseline` desliga a antecipação somente no processo de teste. `deployed` usa a configuração publicada.

```bash
python3 scripts/probe_aurora_route/faq.py baseline
python3 scripts/probe_aurora_route/faq.py deployed
```

## Validação da versão publicada

Em 28/11/2026, o merge `468feac65f130e6ded97b16c769dc449161ded69` (PRs 98, 99 e 100) foi publicado nos dois serviços do Runtime de homologação. O código do executor, da antecipação e do middleware foi comparado por SHA-256 com o conteúdo do commit. Antes de atualizar o serviço principal, a contagem de execuções em andamento ou em fila era zero.

| Serviço | Deployment Railway | Verificação |
|---|---|---|
| Executor sob demanda | `e766622a-002c-4805-a00c-66f10ddd1bd7` | Supervisor em standby, ativado para teste. Processo interno pronto com `idempotent_runs_wait=false` |
| API principal | `f821f962-fa7b-4235-8485-bf6e8531ce0e` | API pronta com `idempotent_runs_wait=true` |

Nos dois processos a configuração publicada foi `OKF_PUBLIC_FAQ_SCOPES=7`. Os testes locais cobriram a exclusão de outros escopos e de snapshots incompatíveis. A amostra hospedada usou apenas a carteira de laboratório.

Às 14h37 BRT, o serviço Playground resolveu a carteira pelo catálogo autenticado de Canais e abriu três conversas reais e independentes na API de homologação. O tempo começa com o envio do turno e termina no recebimento do primeiro fragmento SSE contendo o fato esperado.

| Pergunta | Primeiro fato no Playground | Resposta completa no Playground | Resultado |
|---|---:|---:|---|
| Prazo vigente | 2,051 s | 2,295 s | 45 dias |
| Horário do chat | 1,323 s | 1,427 s | 24 horas |
| Prazo histórico | 1,551 s | 1,873 s | 30 dias antes, 45 atualmente |

O teste instrumentado separado, no grafo da imagem publicada, confirmou uma chamada Gemini por pergunta, a página esperada das três consultas dentro de Aurora e ambos os prazos na resposta histórica. A sessão de operador disponível no navegador pediu login. O tempo de renderização da interface permanece sem medição.

No código candidato, 562 testes unitários passaram. Após o merge, 38 testes dirigidos ao FAQ, busca, isolamento e benchmark passaram no mesmo código arquivado para o deploy.
