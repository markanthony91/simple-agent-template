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
