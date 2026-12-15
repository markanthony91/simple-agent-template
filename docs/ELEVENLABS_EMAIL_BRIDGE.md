# Ponte de e-mail do ElevenLabs

O endpoint legado Fastpay DEMO usa os dados da ligação, sem consultar
sessão, proposta ou pagamento. O portal FastCollect usa a rota por carteira
descrita abaixo.

```text
POST /integrations/elevenlabs/send-demo-email
Authorization: Bearer <ELEVENLABS_RUNTIME_API_TOKEN>
Content-Type: application/json
```

```json
{
  "session_id": "11111111-1111-4111-8111-111111111111",
  "contact_name": "Marcelo",
  "credor": "Fastpay",
  "valor_divida": "R$ 850,00",
  "valor_total": 750.00,
  "valor_parcela": 250.00,
  "forma_pagamento": "BOLETO",
  "parcelas": 3,
  "email": "cliente@example.com",
  "latest_user_message": "Envie para cliente@example.com"
}
```

Na tool Fastpay, `valor_total` é obrigatório e `valor_parcela` é opcional. A rota
aceita `valor_total` ausente como fallback técnico para `valor_divida`; sem
`valor_parcela`, divide o total pela quantidade de parcelas.
O produto é fixo em `cartao_de_credito` neste DEMO. PIX aceita uma parcela e boleto
aceita de uma a dez. O endereço precisa aparecer em `latest_user_message`.

O contrato abaixo continua reservado ao fluxo que já possui sessão e pagamento no
Runtime. Ele não foi relaxado e segue exigindo identidade validada:

```text
POST /integrations/elevenlabs/send-payment-instruction
Authorization: Bearer <ELEVENLABS_RUNTIME_API_TOKEN>
Content-Type: application/json
```

```json
{
  "session_id": "11111111-1111-4111-8111-111111111111",
  "payment_id": "PAY-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "email": "cliente@example.com",
  "latest_user_message": "Envie para cliente@example.com"
}
```

Regras:

- `session_id` precisa ser UUID e existir no Runtime;
- a identidade da sessão precisa estar validada;
- `payment_id` precisa pertencer à mesma sessão e continuar compatível com a
  política publicada;
- o e-mail precisa aparecer integralmente em `latest_user_message`;
- reenvios da mesma combinação de pagamento e destinatário reutilizam o resultado
  persistido;
- `success=true` e `sent=true` significam aceite do provedor, não entrega na caixa;
- o destinatário não é persistido e nunca aparece na resposta.

Variáveis locais:

- `ELEVENLABS_RUNTIME_API_TOKEN`: autentica somente esta entrada do agente de voz;
- `CHANNEL_CONSOLE_AGENT_RUNTIME_TOKEN`: credencial restrita usada pelo Runtime
  para catálogo e disparo de e-mail no Canais;
- `CHANNEL_CONSOLE_ENGINE_TOKEN`: fallback temporário dos fluxos existentes.

## UseDigi e FastCollect no Runtime OSS

O webhook `/api/demo/v1/voice/email` do Playground autentica a ferramenta e
identifica a carteira pela sessão de voz. Encaminha o pedido ao Runtime OSS na
rede privada com o produto, o escopo, o destinatário e os termos confirmados.

```text
POST /integrations/elevenlabs/send-demo-email
X-Api-Key: <OSS_RUNTIME_API_TOKEN>
```

A carteira requer `scope_id > 1` e uma credencial
`CHANNEL_CONSOLE_RUNTIME_TOKEN_SCOPE_<id>`. O campo opcional `status_only`
aceita somente booleano e o padrão é `false`. Após uma resposta ambígua da
Central de Canais, o Runtime consulta `POST /api/engine/v1/dispatch/status`
uma vez com o mesmo corpo e os mesmos identificadores. O limite da operação
é 18 s, com até 3 s para catálogo, 12 s para disparo e 2 s para consulta.

Se a consulta inicial ao catálogo falhar antes de chamar o disparo, a
resposta por carteira inclui `dispatch_started=false`. Apenas nessa etapa
o Playground pode liberar a reserva por falha de catálogo.

Para consultar novamente, o Playground envia o mesmo pedido com
`status_only: true`. O Runtime lê o catálogo e consulta o registro, sem
executar o disparo. Apenas o resultado `accepted` com os identificadores
correspondentes retorna `sent=true`. Ausência de registro, falha na consulta
ou alteração nos dados usados para conferir a assinatura do pedido retornam
`status=unknown`. Isso inclui mudanças na revisão do template ou na data
local de pagamento quando usada pelo template. Não reenvie automaticamente.
