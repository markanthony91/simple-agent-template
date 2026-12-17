# Edição de falas e prévias do escopo 2

O portal envia a redação final ao Gateway. A Central autentica a origem,
resolve a carteira e cifra a autoria. O Runtime aplica o texto sem chamar um
modelo, gerar uma oferta ou iniciar uma ingestão de conhecimento.

## Contrato interno

A Central usa `GET` e `POST` em
`/assistants/{assistant_id}/content-changes` com a credencial de serviço
`X-Api-Key`. Não enviar `Origin`, `X-Scope-Id` ou parâmetros na URL.
O GET confirma a identidade do assistente e responde `ready`. Isso não
garante que uma mensagem específica seja editável.

O POST exige `X-Zerai-Version-Author` e JSON de até 64 KiB com
`category` igual a `Frase`, `scope_id` igual a 2, `tenant_id`, `session_id`,
`thread_id`, `version`, `request_key`, `request_hash`, `original` e `rewritten`.
São opcionais `instruction` e `message_id`. Sem o identificador da mensagem,
o original deve ser uma resposta inteira com uma única ocorrência.
Para mensagens conversacionais também serve um segmento completo e único
que o Runtime separou para exibição.
Com o identificador é possível selecionar um trecho único da resposta.
A Central autentica a autoria cifrada ao consultar o histórico. O Runtime
valida o formato e guarda o selo na versão, fora do contexto do modelo.

## Como o Runtime encontra o trecho

A versão do assistente deve estar atualizada e o Workflow fixado na
conversa precisa coincidir com o documento local vigente. A resposta
deve pertencer à sessão do autor verificado pela Central. Somente o
campo `active_workflow` pode mudar.

### Falas da conversa

O editor localiza uma fala pública que corresponda literalmente ao texto
do assistente no histórico. Na estrutura da UseDigi, ele procura dentro
das etapas, entre as mensagens marcadas com `>`, frases entre aspas ou
crases e variantes de resposta listadas. Ignora blocos de código,
critérios de homologação e histórico editorial. Uma edição pode atingir um
trecho ou uma fala inteira. Se houver duas falas na mesma mensagem, o
restante deve permanecer idêntico.

Por exemplo, suponha que o Workflow contenha a seguinte fala.

> Olá, {{customer_first_name}}! Como posso ajudar?

O portal pode mandar os campos abaixo com os demais dados do contrato.

```json
{
  "category": "Frase",
  "original": "Olá, Lia! Como posso ajudar?",
  "rewritten": "Olá, Lia! Em que posso ajudar hoje?"
}
```

A gravação preserva `{{customer_first_name}}`. O editor também reconhece
o nome do agente, a instituição ou o credor, o valor confirmado e o
vencimento em formato brasileiro quando consegue reproduzir a fala a
partir dos dados da sessão e do perfil. Não muda regras de identificação,
etapas de negociação, System Prompt, AGENTS.md ou documentos OKF.

Se a redação foi improvisada, foi montada fora do Workflow ou não puder
ser localizada de forma única, a edição não cria uma regra genérica.
O portal recebe 422 e a versão permanece intacta. A comparação textual
protege campos e termos sensíveis, mas não certifica equivalência semântica
nem garante que o modelo repetirá uma frase fora da situação prevista.

### Prévias financeiras

Uma prévia exige a simulação da ferramenta de oferta vinculada à
mensagem do cliente. A edição alcança o bloco `cash-quote` ou
`installment-quote`. Se houver uma referência explícita de continuidade
vinculada à pergunta do bloco parcelado, ela acompanha a correção.
Conferimos variáveis, campos financeiros, termos protegidos e a nova
renderização. A falha na validação da prévia não libera a edição comum.

## Concorrência e recuperação

A edição usa o mesmo bloqueio do PATCH do assistente. A versão e o recibo
são gravados na mesma transação. O resultado inclui os identificadores do
assistente, tenant e escopo, `request_hash`, `version`, `replayed` e o estado
`active` ou `unchanged`. Texto idêntico não gera versão. Em caso de resposta
perdida, repetir a mesma chave e o mesmo corpo. O recibo devolve o resultado
original mesmo após outra edição ou restauração, sem reativar a versão antiga.

- 400 ou 413 indica formato ou tamanho inválido. 401 ou 403 exige conferir o acesso.
- 409 indica versão defasada, origem global, chave reutilizada com outro corpo
  ou gravação em andamento. Repetir sem mudanças apenas em caso de concorrência
  temporária. Para editar uma versão posterior, selecionar uma prévia atual.
- 422 indica origem ou texto sem confirmação. A versão permanece intacta.
- 503 indica operação sem confirmação. Consultar repetindo a mesma requisição.

## Ativação e reversão

1. Publicar com `CONTENT_CHANGES_ENABLED=false`. A rota retorna 404 para a
   Central e não cria tabela de recibos.
2. Antes de habilitar, confirmar as credenciais internas e permissão de
   criação no esquema `langgraph`. Com `CONTENT_CHANGES_ENABLED=true`, a
   inicialização cria `oss_content_receipts` caso ausente. Ela guarda chaves,
   hashes e metadados do resultado, sem cópia do chat.
3. Validar o GET pela Central antes de liberar o Gateway e conectar o portal.
   Conferir a autoria no histórico e a prévia em uma conversa nova. Conversas
   já iniciadas preservam a versão fixada.
4. Para suspender, desativar a rota no Gateway, na Central e no Runtime.
   Preservar os recibos. Para desfazer uma redação, restaurar o Workflow na
   Central usando a versão corrente. A restauração gera uma nova revisão.

## Validação local

Usar um PostgreSQL vazio e descartável para cada execução. Definir
`OSS_CONTENT_TEST_DATABASE_URL` somente para esse banco e executar na raiz
com o ambiente Python do projeto.

```bash
PYTHONPATH=src:. python -m pytest -q tests/unit_tests/test_quote_edits.py tests/unit_tests/test_workflow_phrases.py tests/integration_tests/test_oss_content_changes.py
```

A suíte verifica autenticação, isolamento, concorrência, recuperação após
falha transacional e preservação do contexto das conversas. Sem a variável
de banco, os testes de integração são omitidos.

<a id="resumo-apos-o-aceite"></a>

## Resumo após o aceite

A partir da versão 0.25.0, a Central pode incluir os seguintes blocos no
Workflow ativo da UseDigi. São exclusivos do resumo após a criação do acordo
no escopo 2. O Runtime os exclui do prompt do modelo. As prévias, o aceite,
o disparo de e-mail e o tratamento de acordos já registrados continuam iguais.

```agreement-summary
Resumo da sua negociação

Valor da dívida: {{debt_amount}}
{{discount_details}}
Forma de pagamento: {{payment_type}}
Método: {{payment_method}}

{{installment_schedule}}
Total da negociação: {{total_amount}}

Código da simulação: {{payment_code}}

Apenas demonstração

{{next_step}}
```

```agreement-email-request
Qual e-mail você prefere para receber a proposta?
```

Use cada variável uma vez. O Runtime preserva de uma a três quebras de
linha entre os trechos, com até duas linhas em branco na mesma mensagem.
Mantenha `{{discount_details}}` e `{{installment_schedule}}` em linhas
próprias. O Runtime remove essas linhas quando não há desconto ou
parcelamento. Se houver entrada, ela integra o cronograma exato da oferta.

Desde a versão 0.25.1, o aviso é opcional e pode aparecer em qualquer
posição. Você pode escrever “Só para ilustrar”, “apenas demo” ou “Obrigado
por conversar com a gente!”. Ao remover a linha, mantenha no máximo três
quebras de linha entre os demais trechos. Os oito campos dinâmicos seguem
obrigatórios. O Runtime usa o resumo padrão quando identifica uma
contradição explícita como “Não é uma simulação” ou “Pagamento real”.

A versão 0.25.1 também aceita um bloco opcional de rótulos. Por exemplo,
para exibir “Sinal (1ª prestação)” no cronograma quando há entrada,
use o bloco abaixo.

```agreement-labels
{"schedule":"Condições","installment":"prestação","entry":"Sinal","discount":"Abatimento"}
```

Forneça um objeto JSON em uma linha. Cada chave é opcional e aparece no
máximo uma vez. Os padrões são `schedule` (Parcelamento), `installment`
(parcela), `entry` (Entrada) e `discount` (Desconto). Cada valor segue as
regras do texto literal, tem de 1 a 100 caracteres e fica em uma linha sem
espaços nas extremidades. Se o bloco estiver duplicado, tiver chave
desconhecida ou for inválido, todos os rótulos voltam ao padrão. O restante
do resumo continua personalizado. O Runtime mantém a ordem, a numeração,
os valores e os percentuais do acordo.

O texto literal não deve conter números, valores ou instruções internas.
Deixe o canal e a modalidade nas variáveis correspondentes. O campo
`{{next_step}}` usa o pedido de e-mail somente se o serviço ainda não
tentou o envio. O pedido é opcional, tem uma linha de até 300 caracteres
e deve mencionar e-mail. Após a tentativa, o resultado do serviço determina
a frase exibida. A configuração abaixo personaliza a redação em caso de sucesso.
O resultado do envio continua sob controle exclusivo do serviço.

Se o bloco de resumo estiver ausente, duplicado ou inválido, o Runtime
mantém o resumo anterior. Se apenas o pedido de e-mail estiver ausente ou
inválido, entra o pedido padrão. Nos resumos válidos a mensagem armazena
em `additional_kwargs.agreement_summary_fields` exclusivamente os oito
campos de apresentação, com texto vazio para os dois opcionais ausentes.
A Central pode reconstituir a redação exibida sem gravar os valores da
conversa no Workflow. A reversão consiste em restaurar a versão anterior
do Workflow na Central.

### Abertura do chat da UseDigi

No escopo 2, o bloco opcional abaixo personaliza apenas a primeira saudação
simples de uma sessão vinculada com nome do formulário e identidade pendente.
Use uma ocorrência na Etapa 2 e remova a redação fixa concorrente para esse caso.

```opening-greeting
{{greeting}}, {{customer_first_name}}!

Tudo bem? Como posso te ajudar hoje?
```

Para reconhecer o cumprimento no escopo 2, o Runtime trata espaços repetidos,
tabulações e quebras de linha como um espaço. A mensagem original permanece
no histórico e as quebras do modelo de resposta são preservadas.
O Runtime preenche horário de São Paulo (05h, 12h e 18h) e primeiro nome.
Preserva até duas linhas vazias e entrega uma mensagem única para o editor.
O portal deve exibir o texto recebido sem prefixo próprio. A saudação não
confirma identidade. Sem o bloco válido ou quando há um pedido junto ao
cumprimento, o modelo segue responsável pela resposta.

<a id="pedido-cpf-usedigi"></a>

### Pedido de CPF da UseDigi

Desde a versão 0.26.1, o bloco opcional abaixo define a disposição do
pedido dos três primeiros dígitos no escopo 2. Use no máximo um bloco.

```identity-request
Posso te ajudar com isso, {{customer_first_name}}.
Para consultar sua dívida, preciso validar sua identidade. Informe apenas os 3 primeiros dígitos do seu CPF.
```

Entre duas frases use um espaço ou de uma a três quebras de linha.
Uma quebra inicia outra linha, duas deixam uma linha em branco e três
deixam duas linhas em branco. Preserve as três frases e a variável do nome.
Um bloco ausente, duplicado ou inválido mantém o comportamento anterior.

O Runtime exige uma sessão vinculada à mesma carteira, primeiro nome válido
do formulário, identidade pendente e política de três dígitos sem segundo fator.
O bloco formata o pedido de consulta já selecionado pela validação existente.
Em variantes geradas com “Claro, …” ou “Posso te ajudar com isso, …” e o
mesmo primeiro nome do formulário, o pedido de três dígitos usa somente o
separador depois do nome. A resposta mantém o texto gerado e recebe a marca
`workflow_identity_intro`. O editor pode alterar esse separador sem guardar
a frase gerada ou o nome no Workflow.
A identificação em atendimento ativo e os demais pedidos permanecem iguais.

O modelo não recebe esse bloco. Nos turnos elegíveis antes da identificação,
o Runtime retém os trechos provisórios até auditar a resposta, inclusive quando
o modelo inicia uma frase antes de chamar uma ferramenta. A resposta formatada
traz `workflow_identity_request` e `deterministic_reply` em `additional_kwargs`.
Exiba a mensagem uma vez, preservando as quebras e sem adicionar um prefixo.

<a id="envio-usedigi"></a>

## Confirmação de envio na UseDigi

Desde a versão 0.27.0, inclua o bloco abaixo uma única vez no Workflow
da carteira 2. O Runtime remove o bloco das instruções do modelo.

```payment-email-success
Sua proposta foi enviada com sucesso! Confira sua caixa de entrada e a pasta de spam. Se precisar de qualquer coisa, é só me chamar!
```

A frase ocupa uma linha com até 500 caracteres de texto simples. Use letras,
espaços e pontuação, sem variáveis, links, instruções internas ou pedidos de
dados. O aceite pelo canal não garante recebimento nem quitação.

Com carteira e cedente confirmados, o Runtime usa a frase apenas se o envio
retornou `sent: true`. Ela pode aparecer sozinha, no campo `{{next_step}}` do
resumo ou após o aviso de acordo já registrado. O Runtime registra o texto
exato em `additional_kwargs.payment_email_success` junto de
`deterministic_reply: true` apenas quando usa o bloco. Um bloco ausente,
duplicado ou inválido mantém a redação padrão. Para reverter a personalização,
remova o bloco na próxima versão do Workflow.
