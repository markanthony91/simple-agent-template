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
