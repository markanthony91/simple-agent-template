# Agent Runtime — OKF simulator (0.28.1)

## 0.28.1 — leitura paginada de documentos OKF

Para ler o Markdown completo, comece com `okf_read(path)`. Se a resposta
terminar com `OKF_NEXT_OFFSET`, repita a chamada com o mesmo caminho e passe
o número como `offset`. Os deslocamentos contam caracteres do documento.
Desconsidere o prefixo `OKF_CANONICAL_PATH` e o marcador de continuação ao
concatenar. Cada chamada verifica o acesso à versão fixada na conversa.

Para ler uma regra, use `okf_search` e passe o título exato e o número de linha
do resultado a `okf_read_section(path, heading, line=...)`. O número inclui
o prefixo da ferramenta. Títulos repetidos exigem a linha. Repita os argumentos
e use o cursor da própria seção para continuar. O cursor do arquivo não serve
para uma seção.

A seção repete as condições da política. Quando o cabeçalho ocupa mais de
metade do limite de 15.000 caracteres, a apresentação da seção omite
`sources` e `raw_batch_sources` e indica como ler as fontes. Se o cabeçalho
restante com o título ainda ocupar mais de metade do limite, ele é paginado
junto com o texto da seção. O original e a auditoria permanecem acessíveis
por `okf_read`. A prévia administrativa e a seleção automática de FAQ mantêm
seus limites anteriores.

O recibo comercial continua identificando a versão e o hash do original.
Na sessão, `okf_last_read.extent` indica o alcance da última sequência
contígua de respostas da ferramenta. Os valores são `partial`, `section`
e `document`. Pular uma página ou intercalar outro documento interrompe
a sequência. O registro indica o que a ferramenta entregou, sem atestar
a interpretação do modelo. Nenhuma migration ou variável adicional é necessária.

## 0.28.0 — piloto de WhatsApp da carteira 1

A Central prepara uma cópia isolada das instruções com uma lista explícita de ferramentas.
O cadastro exige a correspondência exata de `SCOPE_ONE_OSS_TENANT_ID` e
`SCOPE_ONE_OSS_ASSISTANT_ID` nos dois serviços. Ambos ficam vazios por padrão.
O identificador do assistente deve ser novo. O piloto fica fora da seleção genérica
por nome de grafo e recusa alterações da cópia em uso.

A rota interna autenticada `GET /assistants/{assistant_id}/whatsapp-pilot` verifica
a associação, a habilitação da fila, a publicação OKF da carteira e a resolução de
modelo pela Central. Requer PostgreSQL, Redis, `CHANNELS_LLM_CONTROL_ENABLED=true`,
as credenciais do resolvedor e o serviço OKF da carteira. A resposta de sucesso
contém apenas os identificadores de organização, carteira e assistente.
Validar o acesso do modelo e a entrega da mensagem em ensaios separados.

O Gateway prepara a sessão WhatsApp com carteira e organização explícitas. O
primeiro turno vincula a versão do OKF à sessão. O piloto exige o canal WhatsApp
e uma sessão nova preparada para a mesma carteira. Não permite reutilizar uma
conversa antiga, uma sessão pública ou uma sessão de outra organização.
Para parar novos envios, desativar a admissão na Central e manter os UUIDs
nos dois serviços enquanto houver vínculos ativos. Ver o procedimento de
operação em `zerai-channel-console/docs/PILOTO_ESCOPO_1.md`.

## 0.27.0 — confirmação de envio por e-mail na UseDigi

O bloco opcional [`payment-email-success`](docs/CONTENT_CHANGES.md#envio-usedigi)
personaliza a confirmação no escopo 2 após o aceite pelo canal. O Runtime
preserva a resposta de falha e a redação padrão nas demais carteiras.

## 0.26.3 — escolha do meio à vista na UseDigi

Quando a política vinculada ao escopo 2 permite PIX e boleto à vista, a Sophia pede o
meio de pagamento antes de simular um pedido genérico. Se a ferramenta
receber uma escolha antecipada do modelo, devolve a pergunta ao Workflow sem
criar proposta. A prévia já apresentada na sessão continua válida para a
confirmação ou troca. Uma política com um único meio mantém o fluxo anterior.

## 0.26.1 — pedido dos três dígitos na UseDigi

O bloco opcional [`identity-request`](docs/CONTENT_CHANGES.md#pedido-cpf-usedigi)
define o espaçamento entre frases do pedido de CPF. A sessão fornece o
primeiro nome do formulário. O chat recebe uma única mensagem após a
validação do texto pelo Runtime.

## 0.25.1 — texto livre no resumo da UseDigi

O Workflow pode personalizar ou omitir o aviso do resumo final. O bloco
opcional `agreement-labels` permite trocar os rótulos do cronograma, da
parcela, da entrada e do desconto. Os oito campos dinâmicos continuam
obrigatórios e são preenchidos pelo Runtime.
O modelo padrão continua disponível quando o texto contradiz a simulação.

## 0.25.0 — resumo da UseDigi após o aceite

No escopo 2, o Workflow pode definir o [resumo final e o pedido de
e-mail](docs/CONTENT_CHANGES.md#resumo-apos-o-aceite). O Runtime preenche
os dados do acordo criado e mantém o resultado real de envio. Workflows
sem o novo bloco continuam com o formato anterior.

## 0.24.0 — edição de falas da UseDigi pelo portal

O mesmo pedido de categoria `Frase` permite editar uma fala pública do
Workflow local a partir de uma resposta do chat, mesmo sem proposta.
A substituição usa a redação enviada pelo portal, mantém as variáveis
e preserva o restante do documento. A rota continua desligada por padrão.
Veja [formatos aceitos, testes e limites](docs/CONTENT_CHANGES.md).

## 0.23.0 — edição de propostas no Workflow

A Central pode atualizar a redação de uma prévia à vista ou parcelada da
UseDigi a partir da mensagem da conversa. A rota é privada e fica desativada
por padrão. Veja [contrato, testes e reversão](docs/CONTENT_CHANGES.md).

## 0.22.58 — recuperação de envio por voz

Se a resposta ao disparo de voz por carteira for inconclusiva, o Runtime
consulta o resultado na Central com a mesma requisição. O Playground também
pode consultar o envio com `status_only: true`. Uma consulta nunca envia
e-mail. Veja o [contrato de voz](docs/ELEVENLABS_EMAIL_BRIDGE.md).

## 0.22.57 — continuidade do envio por e-mail na UseDigi

Uma pergunta sobre fechar a mesma proposta preserva o e-mail informado
anteriormente. A Sophia confirma a proposta e a autorização de envio em
conjunto. O resumo é enviado ao endereço informado depois que ambos forem
confirmados, inclusive quando o aceite for em linguagem livre.

## 0.22.56 — troca de meio de pagamento na UseDigi

Ao responder a uma proposta pedindo outro meio de pagamento, a Sophia
considera os meios validados pela política para aquela modalidade. Se
houver apenas o meio já apresentado, a conversa esclarece essa condição
e mantém a proposta disponível para confirmação.

## 0.22.55 — aceite e reuso de acordos na UseDigi

No escopo 2, o classificador de aceite em linguagem livre recebe a prévia
validada e a fala anterior da Sophia. Mencionar o mesmo meio de pagamento
pode fazer parte do aceite. Se a resposta for incerta, a confirmação é
solicitada usando a mesma prévia e a pergunta do Workflow, quando aplicável.

Na mesma sessão, novas tentativas de simular ou confirmar a dívida após o
registro devolvem a oferta, o acordo e o pagamento existentes. A checagem
ocorre na transação que poderia criar o acordo, incluindo chamadas simultâneas.

## 0.22.54 — busca e leitura de seções em documentos OKF longos

`okf_search` consulta o conteúdo completo da versão fixada na sessão e devolve
trechos curtos com o caminho. Em documentos longos, inclui a seção quando
identificável. `okf_read_section` localiza o título no documento inteiro e mantém
a resposta limitada. Se houver `OKF_NEXT_OFFSET`, repita a chamada com o mesmo
caminho e título e use esse valor no argumento opcional `offset`.

## 0.22.53 — resposta sobre parcelamento indisponível na UseDigi

Quando a política do contrato só autoriza pagamento à vista, o Runtime
fornece a modalidade e os meios validados ao modelo. O Workflow orienta
como a Sophia comunica a condição ao cliente.

## 0.22.52 — esclarecimento sem coleta antecipada de e-mail na UseDigi

Quando a pessoa pergunta se pode fechar uma prévia válida, o Runtime mantém
o vínculo com a condição exibida. Se a resposta antecipar a coleta de e-mail,
a Sophia reformula apenas o esclarecimento e aguarda o aceite.

## 0.22.51 — desistência e retomada da prévia na UseDigi

Uma desistência seguida de um pedido de consulta encerra a prévia em aberto
no escopo 2. Uma pergunta sobre fechar mantém a prévia original disponível
para o próximo aceite explícito, sem gerar outra simulação.

## 0.22.50 — consulta antes da proposta na UseDigi

A simulação fica indisponível no turno em que o agente valida a identidade.
A Sophia pode contextualizar a situação do contrato e retomar a negociação
em um novo turno conforme o Workflow. Uma correção explícita da intenção,
como “não falei sobre parcelamento”, retira a prévia pendente da sessão.

## 0.22.49 — limite efetivo de parcelamento na UseDigi

O modelo recebe o limite validado pelo backend para o contrato antes de
simular. Se a parcela ficar abaixo do mínimo, a ferramenta devolve o limite
efetivo e o Workflow orienta a continuação em uma única tentativa adicional.

## 0.22.48 — continuidade do aceite à vista na UseDigi

“Podemos fechar” pode confirmar a proposta vigente exibida no escopo 2.
Quando uma resposta intermediária repetir a condição à vista sem o vínculo
da prévia, uma confirmação retoma a cotação pelo backend. O acordo só é
registrado após o aceite da nova prévia vinculada.

## 0.22.47 — prévia à vista configurada pelo Workflow da UseDigi

Na Etapa 13 do Workflow do escopo 2, use um bloco como este para definir a
apresentação da prévia à vista.

````md
```cash-quote
Para pagar à vista via {{payment_method}}, o total fica em {{total_amount}}.
Podemos fechar nessas condições?
```
````

O Runtime preenche `payment_method` com PIX ou Boleto e `total_amount` com o
total validado da oferta, formatado em reais. Os campos opcionais são
`debt_amount`, `discount_amount` e `discount_percentage`. O percentual vem
sem o símbolo `%`. Um bloco ausente ou inválido usa o formato padrão. A
prévia configurada participa da mesma validação de aceite da oferta exibida.

## 0.22.46 — reformulação contextual na UseDigi

A última tentativa de reformulação recebe o diálogo recente e uma instrução
dedicada à dúvida atual. Ela não carrega instruções operacionais concorrentes
de abertura, geração ou aceite da proposta.

## 0.22.45 — resposta da LLM após validação na UseDigi

O escopo 2 pode consultar os valores da prévia vigente antes do aceite.
Quando um rascunho falha na validação, a LLM pode corrigir a resposta usando as
tools. Se for necessário, a última tentativa pede uma resposta contextual sem
tools. Uma resposta ainda inválida é rejeitada pelo Runtime. O aceite continua
vinculado à proposta e o envio ao acordo registrado.

## 0.22.44 — prévia compacta para diferença de centavos na UseDigi

Na prévia de parcelamento do escopo 2, quando as parcelas regulares
diferem apenas em um centavo, o chat apresenta a quantidade e o valor
médio aproximado. O total e o cronograma de pagamento conservam os valores
exatos. Uma proposta exibida no formato anterior continua elegível para aceite.

## 0.22.43 — início do parcelamento conforme o Workflow da UseDigi

No escopo 2, um pedido de parcelamento sem quantidade segue a etapa de
oferta inicial do Workflow ativo. Uma consulta sobre o limite recebe a
condição elegível, com a quantidade ainda em aberto. A política da sessão
continua a validar a quantidade e o meio de pagamento de cada proposta.

## 0.22.42 — validação da proposta antes da resposta na UseDigi

O escopo 2 reconhece pedidos de parcelas precedidos por expressões como
“Ahh, eu quero” e consulta o limite da política da sessão. Quando o turno passa
pelo modelo após a identificação, o Runtime valida a resposta antes de entregá-la
ao chat para impedir cotação sem respaldo e pedido de e-mail antes do acordo.
O aceite em texto livre continua vinculado à prévia registrada.

## 0.22.41 — pagamento somente à vista na UseDigi

No escopo 2, o Runtime informa a indisponibilidade do parcelamento quando a
política canônica vigente da sessão autoriza somente o pagamento à vista. Uma
nova sessão passa a oferecer parcelamento quando a política publicada o
restabelece.

## 0.22.40 — parcelamento e e-mail antes do aceite na UseDigi

No escopo 2, perguntas como “pode ser parcelado?” e “qual é o limite de
parcelas?” usam a política canônica da sessão para responder com a quantidade
elegível. Quando o turno precisar do modelo, o prompt esclarece a autoridade
da política sobre condições comerciais e o uso editorial dos exemplos do Workflow.

Se a pessoa informar somente o e-mail logo após receber a prévia, a Sophia
pede o aceite da mesma proposta e a autorização de envio. Com a confirmação,
o Runtime usa o endereço fornecido na conversa e o template da carteira.
O endereço fica fora dos metadados e do estado operacional. O fluxo de envio
reaproveita a validação de pagamento e a idempotência existentes.

## 0.22.39 — máximo de parcelas elegível na UseDigi

O atalho do escopo 2 usa o limite calculado pelo validador quando a parcela
mínima reduz o teto da política para aquela dívida. A entrada obrigatória e o
arredondamento em centavos entram na mesma validação usada pela oferta.

## 0.22.38 — parcelamento pela política da UseDigi

No escopo 2, pedidos como “eu gostaria de parcelar” seguem a política canônica
da sessão. A resposta informa o máximo elegível e pede a quantidade. Pedidos
explícitos mantêm a quantidade escolhida quando autorizada. Os valores e limites
do Workflow servem de exemplo para a conversa.

## 0.22.37 — conversa sobre limite e correção de e-mail na FastCollect

Na demonstração web do escopo 5, Sophia explica a alternativa prevista no
Workflow. Um pedido explícito de correção permite coletar o endereço atualizado
e reenviar o resumo da mesma proposta aceita.

## 0.22.36 — registro da proposta parcelada na FastCollect

O Runtime registra pedidos explícitos como “posso pagar em 2 vezes?” e
trata “sim, mas em 2 vezes” como contraproposta. O aceite fica vinculado à
condição que foi registrada e apresentada.

## 0.22.35 — proposta da demonstração FastCollect a partir do Workflow

No escopo 5, o Runtime interpreta escolhas em linguagem livre e valida a
tabela de condições autorizadas do Workflow. O bloco `installment-quote`
formata a proposta registrada. O total e a quantidade de parcelas são
preservados no resumo enviado pelo Canais.

## 0.22.34 — aceite em linguagem livre na demonstração FastCollect

Com uma proposta já apresentada, o chat de demonstração do escopo 5 pode
interpretar aceites livres, como “bora fechar” e “tô de acordo”. O Runtime
confirma o aceite na mesma proposta antes de pedir o e-mail.

## 0.22.33 — continuidade da demonstração FastCollect

Configure `FASTCOLLECT_WEB_DEMO_ENABLED=true` no Runtime do portal de
homologação para ativar a jornada fictícia na carteira 5 pela credencial
autenticada. O título do Workflow pode ser editado. Novas conversas guardam
a etapa dos três dígitos e a condição apresentada, incluindo pagamento à
vista ou boleto em duas ou três vezes. O aceite confirma essa condição e o
Canais usa o mesmo número de parcelas no e-mail.

## 0.22.32 — aceite e envio confiáveis na demonstração FastCollect

O Runtime reconhece aceites como “sim, podemos” e um endereço informado em
frases como “o email é ...”. A coleta e a confirmação do envio passam pelo
Runtime da conversa, com confirmação vinculada à resposta do provedor.

## 0.22.31 — resumo da demonstração FastCollect por e-mail

Após a pessoa aceitar uma condição fictícia no chat da FastCollect, a Sophia
apresenta o resumo e pede o e-mail. O Runtime usa a integração de e-mail da
carteira 5 no Canais. A confirmação indica o aceite pelo provedor.

## 0.22.30 — etapa fictícia de CPF no chat de demonstração FastCollect

No escopo 5, use `# Workflow de demonstração — FastCollect · Escopo 5` como
primeira linha do Workflow ativo e abra uma nova conversa pelo portal
autenticado. Após a Sophia pedir os três dígitos fictícios, o Runtime aceita
qualquer sequência de três algarismos na etapa esperada, incluindo zeros à
esquerda. Depois do aceite, a sessão conserva essa etapa concluída.

A sessão contém apenas o contexto de demonstração e permite apresentar as
condições fictícias do Workflow. O envio de e-mail exige a integração de
resumo da demonstração. A autenticação operacional continua separada.

## 0.22.29 — primeiro nome no contexto do chat FastCollect

No escopo 5, o Workflow pode usar `customer_first_name` para chamar a pessoa
pelo primeiro nome informado no formulário. A identidade continua dependendo
dos fatores requeridos pela política da carteira.

## 0.22.28 — saudação inicial e aceite no chat FastCollect

No escopo 5, uma conversa com o nome informado no formulário responde à
saudação inicial conforme o Workflow. O Runtime verifica a resposta antes de
mostrá-la. A solicitação de CPF e a dica da homologação continuam disponíveis
quando a pessoa inicia a consulta individual.

O chat também pode reconhecer um aceite em texto livre após exibir uma
proposta vigente. A ferramenta revalida a mesma oferta antes de registrar
o acordo. Dúvidas, recusas e respostas condicionais mantêm a proposta em aberto.

## 0.22.27 — mensagem da proposta parcelada no Workflow

Cole um único bloco deste tipo no Workflow de uma carteira e abra uma nova
conversa para usar a versão salva.

````markdown
```installment-quote
Simulei o parcelamento para você.

**{{installment_terms}} — total {{total_amount}}.**

Quer seguir com essa proposta?
```
````

As duas variáveis são obrigatórias. `installment_terms` inclui o meio de
pagamento, as parcelas agrupadas e a entrada, quando houver. `total_amount`
é o total da proposta em reais. Use as variáveis para apresentar os valores
validados. O formato padrão é usado quando o bloco está ausente ou inválido.
O modelo se aplica à prévia de uma proposta parcelada. O aceite, a política,
o resumo do acordo, a consulta comparativa e o e-mail seguem seus fluxos.

## 0.22.26 — primeiro nome no contexto do chat UseDigi

No escopo 2, o Workflow pode usar `customer_first_name` para personalizar
respostas com o primeiro nome informado no formulário da conversa. O dado
serve para apresentação. A identificação e a consulta de contrato seguem
a política da carteira.

## 0.22.25 — aceite em linguagem livre na homologação UseDigi

Após a prévia vigente, uma resposta fora das formas já reconhecidas passa
por uma análise curta de intenção no escopo 2. Uma confirmação explícita
fica vinculada à mensagem e à oferta exibida. A ferramenta revalida os
termos e a vigência antes de criar o acordo simulado. Dúvida, condição e
indisponibilidade da análise deixam a negociação em aberto.

## 0.22.24 — aceite da proposta UseDigi

No escopo 2, respostas como “sim”, “confirmado”, “combinado”, “concordo com a
proposta” e “pode seguir” são aceitas diretamente após a prévia vigente. A
ferramenta confere o vínculo com a prévia e os termos da proposta antes de
registrar o acordo. Respostas ambíguas, negativas ou condicionais continuam
sem autorizar o registro.

## 0.22.23 — abertura do chat UseDigi

Com o nome informado no formulário, a primeira mensagem que contém apenas
uma saudação recebe uma resposta redigida pelo modelo conforme o Workflow.
Se o primeiro rascunho pedir dados de identificação, o Runtime solicita uma
nova redação e entrega apenas uma resposta que passe pela checagem. A
validação de identidade para consultar o próprio contrato segue o fluxo
da carteira.

## 0.22.22 — contexto de negociação na sessão FastCollect

O Runtime guarda o meio de pagamento à vista validado e o vincula à política
fixada na sessão. Após uma pergunta lateral, retoma a mesma negociação quando
a pessoa solicita outro percentual. Um pedido contextual como “e se for 20?”
é tratado como percentual apenas quando a sessão já estava tratando desconto.
A troca explícita de meio é validada pela política. O encerramento ou a troca
de modalidade descarta a escolha anterior. O aceite continua vinculado ao ID
e aos termos exibidos na cotação.

## 0.22.21 — redação da recusa e da retomada FastCollect

Cada chamada de redação recebe somente os fatos e a instrução da etapa atual.
A recusa recebe o teto e o percentual solicitado. A retomada segue sem dados
numéricos. O Runtime insere o meio e a modalidade que a sessão já validou.

## 0.22.20 — retomada de desconto após recusa

No chat FastCollect, reconhecer a recusa de um percentual preserva o meio
escolhido para o próximo pedido. Um reconhecimento sozinho não gera nova
simulação nem registra acordo. A tool valida o novo percentual contra a
política da sessão e o aceite continua vinculado à cotação exibida.
Com o piloto de conversa ativo, a Sophia redige a recusa e a retomada a
partir dos fatos validados. Se a redação estiver indisponível ou divergir
desses fatos, o Runtime exibe a resposta segura da política.

## 0.22.19 — continuidade da negociação FastCollect

Ao recusar um desconto à vista acima do teto no escopo 5, o Runtime informa o
limite da política vigente para o meio já escolhido. Um novo percentual é
validado antes de ser simulado. Na comparação de parcelamento com uma única
opção válida, a resposta apresenta essa condição e pergunta se pode preparar
a proposta. Uma resposta afirmativa abre a prévia correspondente. O aceite da
prévia é a etapa que autoriza registrar o acordo.

## 0.22.18 — variação de abertura na negociação FastCollect

O piloto exclui a abertura usada na resposta anterior da negociação. Se o
modelo repetir essa opção, a resposta validada segue sem uma abertura extra.
Os valores e o aceite continuam vinculados à mesma cotação.

## 0.22.17 — piloto de conversa na negociação FastCollect

Com `fastcollect_conversation_pilot: true` no contexto do Assistant, o chat
FastCollect usa a rota principal para escolher a abertura e a forma de expressar
o próximo passo depois que a identidade e a condição foram validadas. A chamada
é curta e sem ferramentas. O Runtime insere os valores, os limites e os meios
validados e preserva o vínculo do aceite com a cotação exibida. Falha do modelo
ou resposta fora das opções volta à resposta canônica. O piloto atua nas
opções, comparações, consultas de desconto e prévias de negociação da carteira.

## 0.22.16 — consulta de desconto na demo FastCollect

Quando o cliente pergunta sobre desconto à vista, o Runtime informa a condição
da política fixada na sessão. Um teto é exibido como limite. A resposta
preserva o meio que o cliente já escolheu. Se ele informar um percentual por
iniciativa própria, a ferramenta revalida o limite e calcula a simulação. O
acordo exige o consentimento sobre a condição apresentada.

## 0.22.15 — negociação rápida por política da carteira

No chat iniciado pelo formulário, o Runtime pode pular as rodadas de modelo
para escolhas claras de modalidade, meio e quantidade após validar a
identidade. A carteira precisa habilitar `okf_read` e `generate_payment_offer`
e ter uma política canônica, vigente e válida no snapshot da sessão. O caminho
rápido usa os meios, os limites e as entradas declarados pela própria carteira.
Uma carteira com um único meio à vista pode apresentá-lo diretamente para
simulação. A UseDigi conserva seu fluxo atual de Pix e a FastCollect conserva
o desconto explícito à vista da ficha de homologação.

## 0.22.14 — desconto sobre o saldo do principal

Uma política pode declarar `discount_basis: principal_balance` na modalidade
autorizada. A validação e a cotação calculam o desconto sobre o principal
explícito de `debt.principal_balance` e abatem o resultado do saldo atualizado.
A ausência do principal bloqueia desconto positivo quando essa base é exigida.
O formulário público substitui o saldo total e descarta o principal da ficha
modelo. Na homologação autenticada do FastCollect, o Runtime aceita o principal
sintético configurado em `fastcollect_demo_principal_balance` se ele coincidir
com o saldo do formulário. Nesse caso, carrega o percentual pedido explicitamente
até a cotação à vista.
O teto, a base e os meios continuam definidos pela política fixada na sessão.

## 0.22.13 — escolhas e comparação de parcelamento na UseDigi e no FastCollect

Nos chats de homologação dos escopos 2 e 5, após a identificação, o Runtime reconhece
formas curtas de escolher parcelas e pede a quantidade quando a resposta é
ambígua. O comparativo calcula as opções válidas pela política fixada na sessão,
sem selecionar uma proposta. Se o cliente condicionar a negociação a uma data,
o Runtime informa que esse vencimento não pode ser confirmado e mantém o
parcelamento em consulta até o cliente aceitar explicitamente o vencimento padrão.
Quando a política oferece mais de um meio de parcelamento, a quantidade escolhida
fica vinculada à pergunta sobre o meio. A resposta com o meio retoma essa quantidade.
O Runtime reconhece as quantidades de um a dez por extenso e confere a quantidade
contra o limite da política. Para uma vez, oferece consultar o pagamento à vista.

## 0.22.12 — parcelamento no chat da UseDigi

Após a identificação na conversa iniciada pelo formulário, pedidos claros de
parcelamento usam a política da release fixada na sessão. A cotação é gerada
pela ferramenta de pagamento. “Aceito” continua vinculado à cotação exibida.

## 0.22.11 — texto de confirmação da UseDigi

A simulação no escopo 2 convida a confirmar a proposta sem prescrever uma
frase. O aceite continua vinculado à cotação apresentada.

## 0.22.10 — escolha de pagamento no FastCollect

Para escolhas diretas de modalidade, o Runtime consulta a política canônica
da release vinculada à sessão do chat. Reaproveita essa referência quando o
cliente escolhe o meio ou a quantidade de pagamentos e valida novamente as
condições antes de formalizar a proposta.

No chat de homologação iniciado pelo formulário do FastCollect, a simulação
pergunta se o cliente quer seguir. Uma resposta natural, como “Pode seguir”,
aceita somente a cotação exibida naquele turno. A escolha de Pix ou boleto
após uma consulta de desconto continua em simulação até o cliente aceitar
o valor calculado pela ferramenta.

## 0.22.9 — identificação e e-mail no FastCollect

O chat de homologação exibe a dica “Use 123 para continuar” quando solicita
os três primeiros dígitos do CPF fixo da demonstração. A proposta pede o
e-mail no resumo final, após o Runtime validar as condições.

## 0.22.8 — escolha à vista no FastCollect

O chat de homologação reconhece também “pagamento a vista” e “pagamento à vista”
como escolha da modalidade antes de o cliente selecionar Pix ou boleto.

## 0.22.7 — resumo único no FastCollect

No chat de homologação do FastCollect, escolher o meio para pagamento à vista
ou aceitar a entrada apresentada pelo Runtime permite concluir nas condições
validadas pelo OKF. O resumo final inclui o código simulado e solicita o e-mail.
Um pedido de simulação continua exigindo aceite explícito da proposta exibida.

## 0.22.6 — limite de parcelamento no FastCollect

Quando uma solicitação ultrapassa o limite, o Runtime informa o total de
pagamentos da faixa de atraso da política OKF da sessão. A entrada conta
no total. A proposta simulada só vira acordo após confirmação explícita.

## 0.22.5 — saudação no chat do FastCollect

No chat de homologação do FastCollect (escopo 5), depois do formulário,
uma primeira mensagem que seja apenas “bom dia”, “boa tarde” ou “boa noite”
recebe o cumprimento e o pedido dos três primeiros dígitos do CPF em uma
resposta. A dica “Use 123 para continuar” é reservada ao CPF sintético da
homologação.

## 0.22.2 — encerramento a pedido do cliente

O cliente pode encerrar a negociação ou pedir que o agente consulte apenas uma
condição. Se ela for recusada e o cliente dispensou alternativas, o agente explica
o motivo e encerra a resposta. Nesse turno, o chat exibe o texto após a revisão
para evitar mostrar uma contraproposta durante o streaming. O cliente pode retomar
depois com um novo pedido.

## 0.22.1 — continuidade após uma condição recusada

Quando o cliente pede para prosseguir com a mesma condição recusada, o Runtime
pede uma nova condição para consultar. O cliente pode indicar outro meio de
pagamento, solicitar nova simulação ou mudar de assunto.

## 0.22.0 — simulação e aceite do acordo

A ferramenta `generate_payment_offer` apresenta primeiro a simulação, com os valores
e a forma de pagamento. Para fechar, o cliente responde **Confirmo o acordo** logo
após esse resumo. O Runtime confere novamente o saldo, o prazo da simulação e a
política. Uma alteração de condições exige nova simulação e novo aceite. Só o
aceite da simulação vigente registra o acordo e gera o código de homologação.

## 0.21.1 — continuação da conversa entre réplicas

No Runtime OSS, o PostgreSQL ordena os novos checkpoints pela sequência de gravação. Uma réplica pode continuar a conversa mesmo quando o seu relógio está atrás do relógio da réplica anterior. A leitura por identificador continua disponível para inspecionar uma versão ou abrir uma ramificação. [Implantação, compatibilidade e teste](docs/worker-replicas.md#ordem-dos-checkpoints)

## 0.19.6 — catálogo do bridge Lovable para Canais

O `llm-bridge` aceita `GET /v1/models` autenticado e devolve somente os modelos
permitidos em sua configuração. O `POST /v1/chat/completions` e seu streaming
permanecem inalterados. Esta correção exige publicar apenas a função Edge;
não implica deploy do Runtime principal, do Runtime de homologação nem do portal.

## 0.19.5 — limites comerciais somente da política OKF

Fichas de simulador de carteiras novas (escopo maior que 1) ignoram os campos antigos `eligibility` na
leitura e na gravação, inclusive quando vierem de um arquivo já existente.
Sessões de carteira previamente criadas também deixam de expor esses campos ao
Runtime; elas mantêm os dados de cliente, dívida, identidade e o snapshot OKF.
As ofertas continuam dependendo da política publicada, lida e validada no
snapshot da conversa. O simulador global e as sessões legadas permanecem
compatíveis; nenhum arquivo ou conversa existente é apagado por esta versão.

## 0.19.4 — provisionamento de carteiras no Runtime novo

O Runtime OSS agora aceita `POST /assistants` para criar Assistants vinculados a
uma carteira não legada (escopo maior que 1). A criação é idempotente por
escopo e tenant, exige contexto correspondente e não altera Assistants já
existentes. `POST /assistants/search` filtra os metadados enviados por Canais,
evitando reuso entre carteiras. A carteira do escopo 1 e seus caminhos legados
continuam fora deste provisionamento.

## 0.19.3 — resumo de negociação em um balão

Respostas determinísticas de tools, incluindo o resumo de negociação com
código de pagamento de demonstração, mantêm as quebras de linha internas sem
criar balões separados. Respostas comuns continuam usando as partes de entrega;
o streaming e o Runtime legado não mudam.

## 0.19.2 — confirmação em balão próprio

Uma confirmação curta como `Obrigada pela confirmação, Marcelo.` vira uma
parte de entrega separada mesmo quando a resposta contém parágrafos. O texto
continua um único turno no Runtime; o streaming e os demais canais não mudam.

## 0.19.1 — nome informado antes ou durante o chat

Na criação de uma thread de demonstração, `name_provided_before_chat=true`
marca somente perfis enviados explicitamente ao gateway. O perfil sintético
padrão não recebe essa marca. O estado da sessão guarda apenas a origem do nome
(`form` ou `chat`), sem duplicá-lo; o nome informado durante a conversa é
reconhecido após uma pergunta do agente ou uma apresentação explícita. O
Runtime deixa de solicitar novamente o nome já informado, sem mudar
`identity_verified` ou dispensar a validação de CPF da carteira. O Runtime
legado não muda.

## 0.19.0 — partes de entrega no Runtime OSS

Respostas finais de texto podem incluir `additional_kwargs.delivery_segments`
na serialização de `values`, `/runs/wait` e estado da thread. O conteúdo e o
checkpoint continuam um único turno. Parágrafos explícitos têm prioridade;
texto corrido com várias frases pode ser agrupado em até 12 partes. Markdown
estruturado, respostas curtas e respostas de tools permanecem uma parte. Os
fragmentos `messages` do SSE continuam chegando imediatamente; a divisão é
um metadado final para os canais. Apenas o Runtime OSS de homologação usa esse
contrato; o Runtime legado não muda.

No atendimento WhatsApp vinculado a uma carteira, o grafo administrativo
preserva `tenant_id` junto com `scope_id` ao validar uma sessão já fixada pelo
simulador. O deploy desta correção destina-se ao Runtime de homologação.

In the Homologation Runtime, repeated WhatsApp turns retain a portfolio-bound
demo session only when the tenant and scope match. A retry of the same scoped
thread request repairs a session that was interrupted before profile pinning.
This change is for the Agente de Homologação only; do not deploy the principal
or legacy Runtime.

## 0.18.4 — instruções fixadas por conversa no Runtime OSS

No primeiro run de cada thread OSS do agente, `system_prompt`,
`agent_instructions` e `active_workflow` são copiados para uma coluna privada
`instruction_snapshot`. Os runs posteriores da mesma thread usam essa cópia,
mesmo que uma versão global ou local do Assistant seja publicada. Identidade,
permissões de tools, LLM e OKF continuam nos seus contratos próprios e não são
congelados por este snapshot. A coluna é criada de forma aditiva no startup;
não aparece nas respostas de `/threads`.

Threads anteriores à atualização não têm snapshot histórico retroativo: seu
primeiro run após a atualização fixa o conteúdo então ativo. O caminho legado
não é alterado.

## 0.17.11 — fragmentos de texto no streaming OSS

O endpoint OSS `/threads/{thread_id}/runs/stream` emite eventos `messages`
quando o cliente pede `stream_mode: ["messages-tuple", "values"]`. Cada evento
contém somente texto do Assistant; metadados e chamadas de tools não são
repassados nesse canal. Clientes que não pedem mensagens continuam recebendo
apenas `values`. O resultado final, checkpoint e cancelamento permanecem iguais.
Publique somente no Agente de Homologação e valide um chat sintético antes de
considerar o streaming da demo pronto; não altere o Runtime Principal/legado.

## 0.17.10 — histórico de instruções dos Assistants na homologação

O Runtime OSS guarda snapshots imutáveis dos Assistants a cada `PATCH` e oferece
`POST /assistants/{id}/versions` para consultar as últimas 50 versões. O
`expected_version` opcional em `PATCH` evita que uma restauração sobrescreva uma
edição concorrente. A tabela `langgraph.oss_assistant_versions` é criada no
startup do serviço OSS. A versão corrente já existente aparece como baseline;
versões anteriores à implantação não podem ser recuperadas retroativamente.
Publique este Runtime de homologação antes de liberar o histórico no Canais.
Nesta entrega, publicar somente o serviço de homologação; não alterar o Agente
Principal nem o Runtime legado.

## 0.17.9 — OKF ativado por carteira na homologação

O piloto de leitura RAW usa `OKF_RAW_PILOT_SCOPE_ID` (vazio por padrão). Nas carteiras indicadas por IDs separados por vírgula (por exemplo, `2,7`), as tools de navegação, busca e leitura usam `GLOBAL/` e toda a árvore `INSTITUTIONS/<instituição>/` da release fixada na conversa, inclusive outros produtos da mesma instituição. A instituição vem da sessão e deve corresponder a uma única pasta. O contexto operacional do cliente continua sendo resolvido por produto.

Configure `PORTFOLIO_OKF_SERVICE_URL` e `PORTFOLIO_OKF_SERVICE_TOKEN` somente
no Runtime de homologação, apontando para o mesmo serviço OKF usado por Canais.
O serviço OKF deve oferecer o download versionado `/bundles/{id}/archive`.
Em uma conversa nova com `portfolio_context`, o Runtime consulta a versão ativa
do tenant e da carteira, guarda o ZIP validado no volume OKF local e fixa esse
snapshot na sessão. Uma carteira sem versão ativa não herda o OKF global.
Conversas já abertas preservam seu snapshot; o Agente Principal e sessões sem
`portfolio_context` continuam no fluxo anterior. Sem as duas variáveis, o
Runtime mantém o comportamento legado para permitir o rollout controlado.
Publique primeiro o OKF Service 0.2.1, depois o Runtime de homologação 0.17.9
com as duas variáveis e, por último, Canais 0.65.5. Antes de anunciar a entrega,
valide uma release sintética em uma carteira, uma conversa nova com o snapshot
correto, a conversa antiga preservada e o Agente Principal inalterado.

## 0.17.7 — sessão de carteira no PostgreSQL

O adaptador PostgreSQL agora fixa cada thread de Playground ao tenant e à
carteira antes da chamada do modelo. Sem fixture própria, a sessão permanece
sem devedor; ela nunca recebe o fixture global. Um vínculo existente de outra
carteira é recusado. Este ajuste é necessário para que os Assistants de
homologação consigam iniciar uma conversa.

## 0.17.6 — LLM por carteira na homologação

O Runtime OSS pode consultar as conexões LLM criptografadas em Canais para
cada Assistant de carteira. O recurso é ativado apenas no serviço de
Homologação por `CHANNELS_LLM_CONTROL_ENABLED=true`; o Principal continua com
as variáveis LLM atuais. Consulte
[docs/HOMOLOGATION_LLM_CONTROL.md](docs/HOMOLOGATION_LLM_CONTROL.md).

## 0.17.5 — tools por Assistant na homologação

O contexto **servidor** do Assistant pode incluir `"allowed_tools":
["okf_index", "okf_read", "verify_and_get_customer"]`. Quando presente, essa
lista limita tanto as tools apresentadas ao modelo quanto a execução de chamadas;
ela só pode restringir as tools já habilitadas no registro global. Uma lista
vazia desabilita todas. Sem o campo, o comportamento anterior permanece.
Não aceite `allowed_tools` de mensagens ou parâmetros enviados pelo cliente.
Para ativar por carteira, o serviço que prepara o Assistant precisa persistir e
entregar a lista no contexto confiável dele; o cadastro do Canais sozinho ainda
não faz isso. A configuração deve ser validada com fixtures e OKF da carteira
antes de habilitar tools de negociação e envio.

## 0.18.1 — perfil isolado da demo pública

No Agente de Homologação OSS, `POST /threads` aceita `demo_profile` somente
quando a thread traz Assistant, escopo e sessão de demo válidos. O Runtime
confere o escopo com o contexto persistido do Assistant e fixa nome, valor e
dias de atraso na nova sessão. O perfil pode incluir CPF valido e telefone
brasileiro em E.164; quando presentes, tambem ficam fixados apenas na sessao.
A ficha do simulador da carteira não é alterada. O gateway do Playground só
aceita esses campos do backend da demo na primeira mensagem, nunca de uma
thread existente. A release OKF da
carteira continua fixada na criação da sessão.

## 0.14.13 — isolamento do Playground por carteira

Assistants com `portfolio_context` fixam cada novo thread ao `scope_id` da
carteira. O simulador passa a ter um fixture separado por carteira; na ausência
dele, `verify_and_get_customer` retorna `customer_not_found`, as tools financeiras
continuam bloqueadas e o Workflow ativo decide a resposta. Sessões de formulário
e o fixture legado permanecem compatíveis.

Consultas OKF dessas sessões leem `GLOBAL/**` e, quando existe um devedor
configurado, somente a árvore exata resolvida para empresa, instituição e produto.
Uma carteira vazia não consegue listar, buscar ou ler a árvore de outra carteira.

## 0.14.11 — compatibilidade da retomada com o provedor

A retomada mantém a abertura no histórico, mas omite essa última mensagem apenas
no pedido de continuação ao modelo. Evita resposta vazia (`no_content`) observada
no canário; não aceita respostas incompletas nem cria mensagem humana artificial.

## 0.14.10 — pausa nos fragmentos do Playground

O stream nativo `messages`/`messages-tuple` também separa a abertura da continuação. Fragmentos são divididos sem repetir texto, tool calls ou contagem de tokens; o prefixo adicional retido é limitado a 512 caracteres. Preserva o caminho `values` usado pelo WhatsApp.

## 0.14.9 — continuação após a abertura

Quando a LLM encerra o turno somente com a frase de verificação, o runtime retoma o mesmo agente uma única vez. Preserva a sessão e as tools, não injeta mensagem do cliente e não exige um evento externo. Se a LLM repetir somente a promessa, informa indisponibilidade e encerra sem loop. A pausa de entrega continua em cinco segundos. [Contrato](docs/negotiation-continuation.md).

## 0.14.7 — pausa de entrega

Separação da frase existente de verificação e sua continuação por cinco segundos no streaming, sem nova tool ou alteração de instruções/cálculos. [Contrato](docs/cash-message-delay.md).

Consultas de estado e histórico reutilizam o checkpoint já carregado pelo
`langgraph-runtime-inmem 0.34.0`. O build valida o hash do pacote antes de
aplicar a correção e falha com segurança se a dependência mudar. Persistência,
formato dos checkpoints e dados existentes permanecem inalterados.

Após criar uma proposta, o chat apresenta um resumo com dívida, modalidade e método. Parcelamentos usam blocos separados, uma linha por pagamento, identificação da entrada quando existente e total da negociação ao final. A economia só aparece quando há desconto. Os valores vêm do resultado da tool. O frontend 0.6.5 preserva as quebras de linha e impede que `R$` seja interpretado como fórmula matemática.

Contrato canônico por modalidade e entrada opcional em `generate_payment_offer`.
O backend separa desconto à vista de parcelado, valida valores mínimos e preserva
a exigência de entrada por atraso. Entrada integra o total de pagamentos e não
liquida sozinha o acordo. Veja [contrato e orientação do gerador](docs/policy-contract/README.md).

Recuperação de política auxiliar: a tool retorna `canonical_policy_required`
e `canonical_policy_path`; a LLM precisa ler esse documento no OKF e pode tentar
novamente uma vez com os mesmos termos. Política incompleta, referência inválida,
escopo incompatível e falta de recibo continuam bloqueando a oferta.
`utc_now` mantém o nome legado, mas retorna ISO 8601 no fuso `America/Sao_Paulo`,
com offset explícito. Timestamps de banco e logs continuam em UTC.
Veja [contrato e validação](docs/canonical-policy-local-time.md) e
[deploy e bloqueio encontrado no OKF publicado](docs/RELEASE_0141_2026-09-28.md).

Implementação de `get_boleto_second_copy`, com persistência transacional de
acordos e instruções emitidas. Consulta por identidade e vínculo cadastral confiável,
sem criar outra oferta ou disparar mensagens. Reset Demo limpa somente a origem.
Consulte [contrato, limites e exemplos para Workflow/AGENTS.md](docs/boleto-second-copy.md).
Publicado no Railway; novos disparos Demo continuam com IDs próprios e não são
automaticamente vinculados ao mesmo acordo.

Após identificação, `verify_and_get_customer` e `get_customer` incluem `company`,
`company_source`, `okf_directory` e `okf_context_status`. O campo opcional `company`
do cadastro tem prioridade; nas sessões Demo, é preservado nos dados da dívida,
inclusive após reset. Não há migração nem preenchimento dos cadastros existentes.

Sem empresa cadastrada, uma única correspondência de instituição/produto na árvore
`COMPANIES/<empresa>/INSTITUTIONS/<credor>/<produto>` do snapshot da sessão pode
orientar a busca (`company_source=okf_snapshot`). Essa origem não confirma vínculo
cadastral. Duas correspondências retornam `ambiguous`, sem empresa inferida ou
diretório escolhido; ausência ou falha retornam `not_found` ou `unavailable`.
Empresa explicitamente cadastrada sem correspondência não permite escolher outra.

O diretório é descoberto entre pastas existentes, com grafia canônica e fronteira
do bundle verificadas. Não lê condições comerciais nem registra recibo de leitura:
a LLM deve consultar `okf_index` nesse diretório e ler a política aplicável antes
de gerar uma oferta. Workflow e validações financeiras permanecem inalterados.

Quando `okf_index` recebe um diretório inexistente, retorna em
`OKF_CANONICAL_PARENT` o ancestral existente mais próximo, com a grafia canônica
e seus destinos disponíveis. Por exemplo, `COMPANIES/empresa-inexistente/produto`
retorna `COMPANIES` quando esse diretório existe. O runtime não escolhe outra
instituição nem altera políticas ou Workflow; o agente continua a navegação
pelas opções retornadas. Publicado no deployment
`7c602efb-95dd-4bb6-a811-081b17b81281`; avaliação no Playground pendente.

O contexto de e-mail inclui `upcoming_installments`: parcelas restantes do boleto,
com os valores exatos do acordo e o mesmo dia de vencimento nos meses seguintes,
limitado ao último dia quando o mês for menor (America/Sao_Paulo). PIX, parcela final e ligação sem cronograma
retornam `none`, ocultando a seção. A regra é da simulação; não altera os dados
financeiros nem cria vencimentos no banco. Requer o template atualizado no Canais.

Na confirmação de proposta parcelada por boleto, cada parcela é apresentada
em uma linha, preservando os valores e a ordem retornados pelo gerador.

O comando `/reset-demo` retorna uma confirmação terminal compatível com o
transporte WhatsApp, tanto em sucesso quanto quando indisponível. O reset
continua preservando cadastro e snapshot OKF da sessão.

As tools registram tempos por etapa e a busca OKF usa um índice local limitado
por tamanho e versão imutável do bundle. Veja [medição e cache OKF](docs/OKF_TOOL_PERFORMANCE.md)
para limites, benchmark sintético e validação. A versão 0.13.6 foi publicada no
Railway; os ajustes 0.13.7 e o comparativo estão em
[geração de ofertas](docs/OFFER_FLEXIBILITY.md). A bateria adicional passou em
341 casos e registrou uma falha preexistente na baixa parcial do simulador;
veja o relatório antes de validar o ciclo completo de liquidação.

O armazenamento operacional fecha conexões SQLite ao terminar cada acesso.
Leituras de sessões existentes não reservam o escritor nem regravam o estado.
Identificação, recibos OKF e pagamentos mantêm suas transações de escrita.
Detalhes e limites de validação: [acesso ao estado](docs/RUNTIME_STATE_IO.md).

Benchmark de busca OKF, navegação no Playground e recursos Railway:
[resultados de 25/09/2026](docs/OKF_BENCHMARK_2026-09-25.md).
Experimentos isolados, sem alteração do runtime publicado.

O Runtime expõe uma ponte HTTP autenticada para agentes de voz enviarem uma
instrução de pagamento já criada na sessão. A ponte recebe somente `session_id`,
`payment_id`, `email` e a última fala do cliente; valores e condições continuam
fixados e revalidados pelo Runtime. Consulte
[a integração ElevenLabs](docs/ELEVENLABS_EMAIL_BRIDGE.md).

O contexto de e-mail não envia mais o aviso de código inválido removido do
template.

O contexto do e-mail informa a data de envio no fuso de São Paulo e indica ao
template quando a linha de parcela deve ser ocultada para PIX.

O resumo apresentado ao cliente mantém os valores e a instrução simulada, sem
expor o identificador interno da proposta.

A LLM interpreta a escolha atual na conversa completa, incluindo confirmações
curtas e mudanças de intenção. O backend não interpreta frases nem força chamadas
de oferta; valida identidade, evidência OKF, elegibilidade, limites e meios.
Erros recuperáveis de consulta permitem uma nova tentativa por mensagem.
Sucesso continua sendo apresentado sem uma chamada adicional ao modelo.

O desconto da proposta segue a política publicada do credor. Contratos legados
usam `offer_discount_percentage`; contratos com `max_discount_tiers` partem de
0% e só aceitam `discount_percentage` quando há pedido explícito de desconto,
limitado pela faixa de atraso da política, sem teto adicional no simulador. O backend não
interpreta a conversa para decidir se houve esse pedido.

Os meios também são definidos por modalidade: no piloto Will Bank, PIX é somente
à vista e parcelamento é somente por boleto.

Toda proposta simulada criada por PIX ou boleto agora solicita um e-mail para o envio das instruções.

Respostas transacionais determinísticas agora encerram com metadado terminal compatível com o transporte do WhatsApp.

Novas sessões de demonstração usam a carteira configurada no Zerai Channel Console como instituição da negociação.

Identity verification and customer lookup execute atomically through
`verify_and_get_customer`. A successful call returns the pinned customer balance;
a failed call returns no financial data. The identity result returns to the model
so the active Workflow controls the next message. Payment creation and delivery
remain backend-rendered return-direct operations.

Customer balance comes from the session fixture pinned by the backend.
Commercial eligibility, limits, validity, payment methods and delivery channels
come from the published OKF policy that the model finds and reads for that session's
institution and product. The model passes the canonical policy path with the
customer's choices; the backend validates the read receipt, scope, lifecycle and
terms before applying the creditor-owned discount.

The synthetic negotiation flow now generates the offer, agreement and invalid
dummy PIX/boleto in one transaction after the customer requests complete terms.
There is no internal human approval or separate offer confirmation. After the
customer explicitly supplies an email, the runtime can send the simulated payment
instruction through the configured Zerai Channel Console. Provider acceptance is
session-bound and idempotent; it does not prove inbox delivery. PIX/boleto remain
invalid simulations, and settlement remains operator-only.
The pilot uses the canonical test scope `Will Bank` / `cartao_de_credito`.
For a personal negotiation, the model progressively locates and reads the exact
institution/product policy. The payment tool accepts only that canonical path and
fails closed when the document was not read, is not published/current, belongs to
another scope or does not authorize the requested terms.
General institutional questions use the same progressive OKF navigation.
They never request identity data unless the user explicitly changes scope to
their own account, debt, proposal, payment or contestation.

The backend now has a create-only contract for a future Demo form. It accepts
full name, CPF, E.164 phone, debt amount and days overdue, resolves the creditor
server-side from Zerai Canais and pins the resulting fixture to one new LangGraph
thread. Existing Playground fixture editing and existing conversations are unchanged.
The same persistent SQLite database stores the Demo relationship as normalized
tenant, portfolio, customer, debt and session rows. Existing tools keep reading the
session by `thread_id`; no parallel customer tool or provider dependency was added.
Repeating the exact form/thread is idempotent, while changing data under an existing
thread is rejected.
An inbound thread without a prior form is persisted as unbound: it has no customer
or debt fixture. It may use institutional OKF tools and
`verify_and_get_customer`, which returns `customer_not_found`; offer and payment
tools remain blocked. The active Workflow owns the customer-facing response.
Preparing an existing form-backed thread is a no-op and preserves its normalized
context.
Legacy direct threads that predate this marker fail before inference and require
the existing `/reset-demo` rotation; their old context is never reused silently.
For future-form sessions, the presentation uses the Canais **Cedente** as creditor
and the selected Assistant's `agent_profile.name` as the agent name. The backend
renders only `{{credor}}` and `{{nome_agente}}`; this is not delegated to the LLM.
See [future Demo form](docs/FUTURE_DEMO_FORM.md). This remains a synthetic lab;
the operation is not a public customer-data endpoint.

In a future-form Demo conversation, the exact command `/reset-demo` resets the
same session: it retains the pinned form/creditor and OKF snapshot, clears
identity, offers, agreements, dummy payments, outbox records and transient state,
and excludes prior messages from subsequent model context. Earlier checkpoints
remain available for audit.
The command does not call the LLM or any channel; Playground sessions return
`Comando indisponível nesta sessão.`

The operator Dataset catalog exposes titles, declared types/status, and bounded
matching excerpts from the complete Markdown text. Search is literal,
case/accent-insensitive and includes paths, YAML metadata and bodies; no LLM,
embeddings or document rewrite. Requests pin an immutable bundle ID, including
full-document preview. Existing collection tools and their limits are unchanged.
Catalog inputs are bounded (200 search characters, 2,000 documents, 40 MB encoded
bundle, 200,000 characters/document); symlinks and traversal are rejected.
Missing/invalid metadata is labeled, never interpreted as approval.

Publication, browser checks and rollback:
[Dataset search release](docs/DATASET_SEARCH_2026-09-15.md).

Identity policy is configured in Simulator (`identity_policy`): CPF `full`,
`first4`, or `last4`; secondary `full_name`, `birth_date`, `both`, or legacy `either`;
1–10 attempts. Backend pins the policy/fixture on the first turn and appends its
contract to the existing prompts without exposing expected values. Failed checks
revoke debt/offer access and expose only a generic error; the limit requires human
review. Existing fixtures default to full CPF + either secondary, three attempts.
After verification, `get_customer()` reads only the pinned customer, without asking
the model to reconstruct a partial CPF. Full-CPF legacy callers remain supported.
Names normalize case, spaces and accents, never fuzzy matching. Birth dates use ISO.
This is a synthetic lab, not strong authentication for real customer data.
For the current pilot, the persisted policy is `first3` with no secondary factor.
The backend rewrites identity solicitation to request only those three digits,
even when a model adds name or birth date to its draft response. The tool also
uses the exact three digits from the current human message, so a model cannot
alter them or truncate four or eleven supplied digits into an accepted value.

The read-only `list_tools` result now includes `usage_description` and `parameters`
from the runtime's actual tools, excluding injected ToolRuntime arguments.
Registry summaries remain separate; enabling and execution semantics are unchanged.

Published runtime/chat and direct sharing validation: [2026-09-15 release](docs/RELEASE_2026-09-15.md).

LangChain/LangGraph runtime, controlled OKF tools and synthetic debt negotiation.
The separate `agent-chat-ui` repository provides the Next.js frontend.
This release does not modify WhatsApp or the original FastAPI console.

Published status and evidence: [Railway release 2026-09-14](docs/RELEASE_2026-09-14.md).

### PostgreSQL session canary

SQLite remains the default. To benchmark durable conversation state and OKF
receipts on an isolated PostgreSQL database, set `SESSION_BACKEND=postgres` and
`SESSION_DATABASE_URL`, then run:

```bash
python scripts/apply_postgres_migrations.py
python scripts/benchmark_session_backends.py
```

The migrations create the `runtime`, `okf` and reserved `langgraph` schemas,
plus indexed session context, OKF receipts, payment agreements and payment
instructions. The canary supports session state, identity, OKF reads, payment
offers, payment status and boleto second-copy lookup. The benchmark uses only
synthetic data, checks reset and cross-session ownership, and removes its rows
after each run. No production cutover is performed by these commands.
The isolated OSS canary can also start with an empty conversation history;
import Assistant configuration separately and follow
[the controlled deployment guide](docs/DEPLOYMENT.md#isolated-oss-postgresql-canary).
With `OSS_RUNTIME_REDIS_ENABLED=true`, the isolated Runtime stores run input and
results in PostgreSQL and uses Redis database 1 for worker wake-ups and live
streaming. The principal `langgraph dev` service remains unchanged.
Interrupted worker runs expire after a renewed PostgreSQL lease and end as
`worker_lost` without automatic replay of possible external actions.
With Redis-enabled OSS 0.20.0, set `OSS_RUNTIME_WORKERS` for concurrent turns
per process (default 1). `OSS_RUNTIME_PARALLEL_ASSISTANTS` optionally limits
extra consumers to a comma-separated list of assistant IDs. The first consumer
continues to serve every assistant. The runtime's short-operation Postgres pool
defaults to 8 connections per process (`OSS_RUNTIME_DB_POOL_SIZE`).
A client with the run ID from the POST can reconnect through
`GET /runs/{run_id}/stream` on any API replica. The final values snapshot
includes the complete reply. Reconnecting receives future message fragments.
If a worker dies during a tool call, reconcile the failed turn using the run ID
before submitting another. See the [replica storage audit](docs/evidence/aurora-replica-storage-2026-11-28.md),
[Aurora model timings](docs/evidence/aurora-llm-route.md) and the
[1,000-conversation load tests](docs/evidence/aurora-runtime-capacity.md).

The OSS `/info` readiness check now requires PostgreSQL and, when enabled, Redis
to answer.
An SSE client using `on_disconnect=cancel` requests cancellation promptly;
without that option, it can query the final result by run ID after reconnecting.

The benchmark compares SQLite `DELETE/FULL`, `WAL/FULL`, `WAL/NORMAL` and
PostgreSQL, including four concurrent writers by default. `BENCHMARK_ROOT=/data`
can place the temporary SQLite databases on a canary volume. Model calls emit
only timing, character counts, tool counts and provider token usage; prompt and
message content are never logged. Queue tuning is opt-in through
`LANGGRAPH_QUEUE_POLL_SECONDS` and `LANGGRAPH_N_JOBS_PER_WORKER`; their defaults
remain 0.5 seconds and one job for backward compatibility.
Real-model results and remaining blockers: [Qwen E2E 2026-09-14](docs/QWEN_E2E_2026-09-14.md).

Candidate changes, isolated tests and publication boundaries:
[OKF ingestion and grounding](docs/OKF_INGESTION_GROUNDING.md).
RAW instructions now distinguish uppercase domain roots from lowercase new slugs.
Published legacy paths remain readable without silently redirecting repeated roots.
The Playground receives a post-stream numeric diagnostic, NOT a text safety gate.
The [synthetic pilot bundle](examples/pilot-okf/index.md) remains a draft proposal;
tests approve a copy only in temporary storage, never in the live bundle.

## Run

```bash
uv sync --dev --frozen
# Configure the names in .env.example in your server environment.
uv run python -m simple_agent.startup
```

Canonical LLM configuration: `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`.
Chat and RAW ingestion use the same OpenAI-compatible adapter. Legacy
`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `SIMPLE_AGENT_MODEL` are fallback only.
Streaming uses the SDK; no automatic retry after partial text. No new inference server or tunnel.

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
docker build -t agent-runtime:0.2.2 .
```

Tests force synthetic credentials and temporary storage. They do not call Qwen.
The optional legacy integration test remains skipped; see
[validation](docs/VALIDATION.md) for full local protocol/browser evidence.

## Architecture and deployment

[Architecture](archi.md) · [Deployment and rollback](docs/DEPLOYMENT.md) ·
[Approved policy contract](docs/POLICY_CONTRACT.md) · [Progress](progress.md).

Only a synthetic single-operator laboratory is supported by the current anonymous API.
An approval checkbox is not administrative authentication. Do not expose customer
data or real financial actions through this deployment.
# Shared pilot chat

## Agent profile and LLM settings (0.3.0)

The managed `agent` graph reads optional Assistant context fields:

- `llm_settings`: `temperature` (0-2), `top_p` (>0-1), `max_tokens` (integer,
  1-32768). Missing/null values leave the existing server/provider defaults in
  effect; they do not silently select a temperature. Parameters apply to each
  model call, including tool rounds, without changing the shared model instance.
- `llm_integration`: `primary` (default `default`) and optional `fallback`.
  Values select server-registered `default`, `lovable` or `external` connections.
  The UI cannot inject an endpoint, model name or API key.
- `agent_profile`: `name` (80 characters), `role` (500), `tone` (200).
  Nonempty fields append the current identity/style to the composed prompt.
  Empty fields preserve existing behavior. The profile instructs the model to
  prefer the configured identity/style over conflicting prose, but does not
  replace backend identity, policy or consent guards. This is model guidance,
  not a guarantee of literal output. RAW compilation retains its own defaults.

`okf_admin` operations `get_llm_config` and `validate_runtime_settings` expose
safe model metadata/defaults and validate changes before the UI saves native
Assistant versions. Sanitized endpoints, models, timeouts, proxy/credential status
are returned; credential values are never returned. Runtime validation
also rejects unknown settings, non-finite/out-of-range numbers and model/URL
overrides. The UI shows provider-default sampling values as unspecified, since
the server cannot report the provider's effective default. Output limits remain
subject to the provider's context window; small limits can truncate responses.

Settings affect subsequent runs; use a new conversation for comparisons so
existing messages do not carry the previous persona. Saving preserves unrelated
Assistant context and confirms persistence/version before showing success.
Fallback retries one failed inference on the selected backup only for connection
errors, timeouts, HTTP 408/429/5xx, before any streamed chunk. It preserves the
same history, tools and parameters and never reruns the graph or an executed tool.
Partial streams, cancellations, invalid parameters, authorization/billing errors
and refusals are not retried. It starts with the primary again on the next model
call. The final message records `additional_kwargs.llm_route`; logs include
connection IDs/error type/status, not provider error bodies or credentials.
RAW compilation still uses only the default connection.

Delivery evidence: [LLM/profile settings](docs/LLM_AGENT_SETTINGS.md).
Lovable setup: [dedicated authenticated bridge](integrations/lovable/README.md).

The default LLM is pinned by server `LLM_MODEL` (legacy fallback `SIMPLE_AGENT_MODEL`).
Optional connections use `LLM_LOVABLE_*` and `LLM_EXTERNAL_*` variables shown in
`.env.example`. Each connection pins its own model and key. Neither message text
nor Runnable `configurable.model` can inject a model. Operators select configured
connections through versioned Assistant context. Credential values stay on the backend. Use synthetic data in this lab:
the shared link is not an authenticated, read-only guest role.

## RAW instruction history (0.2.7)

`save_agents` creates a sequential version with UTC timestamp and content, and
`get_agents_versions` returns newest first (`limit` 1-100, default 20; `offset`
>= 0). `get_agents` returns the active version. Existing legacy/default content
is retained as v1 when the first versioned save creates v2. History and active
content are committed together using the existing atomic writer and volume lock.
The canonical file is `raw/agents_versions.json` under `OKF_DATA_ROOT`; the old
`raw/AGENTS.md` is kept intact for recovery. No model call is required for saves.

Rollback to an older backend requires exporting the chosen history content to
legacy `raw/AGENTS.md` before switching images; retain history and backups.
The frontend 0.2.0 displays revisions and restores by creating a new save.

Published on 2026-09-16: backend deployment
`7eb7e7ab-4907-4e58-8d5e-ee601e33fd20` (source `c5e99c9`) verified at 0.2.7.
Private pre-rollout backup: `/data/backups/pre-instruction-versions-20260916T194309Z`.
31 conversation states, the managed Assistant configuration and 4148 Markdown
hashes matched after deployment. The published frontend save/history/reload check
passed with identical RAW content. Full evidence and rollback details:
[frontend release notes](https://github.com/markanthony91/agent-chat-ui/blob/feat/instruction-versions/docs/INSTRUCTION_VERSIONS.md).

## Lovable connection preparation (0.3.2)

The dedicated bridge supports a public SHA-256 verifier of a separate Railway
bearer token, so no provider credential needs to be copied into a chat or source.
Connection registration and enabling fallback are separate operations. Marcelo
retains control of activation in the LLM tab; preparing the connection does not
change the current Qwen selection. See [connection evidence](docs/LOVABLE_CONNECTION_2026-09-17.md).

The completion check accepts repeated identical stop/tool-call markers emitted
by the gateway while still rejecting missing, mixed or truncated finishes.

## Discounts by overdue range

Executable OKF policies may use `negotiation.discount_tiers` instead of a fixed
`offer_discount_percentage`. The Runtime selects the percentage from trusted
session debt data, validates the entire table and preserves existing fixed-rate
policies. See [the policy contract](docs/POLICY_CONTRACT.md).

### Capacidade por canal e carteira

O Runtime OSS com PostgreSQL e Redis pode distribuir os turnos de chat web e WhatsApp entre carteiras e antecipar a capacidade para campanhas. A opção de fila justa mantém a ordem das mensagens em cada conversa. A configuração hospedada comporta uma origem e um serviço de execução sob demanda, com quatro executores cada. [Operação, pré-aquecimento e retorno](docs/runtime-capacity-operations.md). [Escala publicada, limites medidos e decisão sobre WhatsApp](docs/evidence/escala-runtime-whatsapp.md).

## Histórico do assistente OSS

A criação e a atualização do assistente salvam a revisão na mesma transação
do registro ativo. O campo `version_audit` existe apenas no histórico retornado
por `POST /assistants/{assistant_id}/versions`. Ele lista os textos efetivamente
alterados em `changed_fields` e inclui a atribuição cifrada opcional recebida em
`X-Zerai-Version-Author`. Somente a Central emissora autentica esse conteúdo.

Atribuição ausente indica uma chamada sem identificação da Central. Versões
anteriores à mudança não recebem autoria retroativa. A restauração cria outra
versão com a sua própria atribuição. O histórico usa a tabela de versões existente.
A edição pelo portal também registra recibos quando habilitada.
