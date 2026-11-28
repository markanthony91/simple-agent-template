import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { EventEmitter, once } from "node:events";
import { readFile, readdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";

export async function startReceipts(c, { gatewayBase, token, appSecret }) {
  assert.match(c.socket, /^\/tmp\/oss-runtime-lab-[\w.-]+(?:\/[\w.-]+)*$/);
  assert.equal(new URL(gatewayBase).hostname, "127.0.0.1");
  assert.match(token, /^[a-f0-9]{64}$/);
  const load = (name) =>
    import(pathToFileURL(c.canais + "/src/" + name + ".js"));
  const [
    { createApp },
    { createWhatsAppAgent },
    { createWhatsAppStore },
    { createGatewayClient },
    { vault },
  ] = await Promise.all(
    [
      "server",
      "whatsapp-agent",
      "whatsapp-store",
      "gateway-client",
      "crypto",
    ].map(load),
  );
  const { Pool } = createRequire(c.gateway + "/package.json")("pg");
  const connection = { host: c.socket, port: Number(c.port), user: "lab" };
  // An exclusive database avoids colliding with the Runtime or gateway schema.
  const admin = new Pool({ ...connection, database: "postgres", max: 1 });
  try {
    await admin.query("CREATE DATABASE canais_lab");
    await admin.query("CREATE ROLE channel_console_app NOLOGIN");
  } finally {
    await admin.end();
  }
  const db = new Pool({ ...connection, database: "canais_lab", max: 6 });
  let timer, relay, server, agent;
  const close = async () => {
    clearInterval(timer);
    if (server?.listening)
      await new Promise((resolve) => server.close(resolve));
    await relay;
    await db.end();
  };
  try {
    const dir = c.canais + "/migrations";
    for (const name of (await readdir(dir))
      .filter((n) => /^\d+_.+\.sql$/.test(n))
      .sort())
      await db.query(await readFile(dir + "/" + name, "utf8"));

    const credentials = vault(randomBytes(32).toString("hex"));
    const store = createWhatsAppStore(db);
    await store.save(
      credentials.encrypt({ app_secret: appSecret }, "whatsapp-agent-config"),
      0,
    );
    const privateName = "gateway-lab.railway.internal";
    const client = createGatewayClient({
      baseUrl: "http://" + privateName,
      token,
      fetcher: (url, options) => {
        const dest = new URL(url);
        assert.equal(dest.hostname, privateName);
        return fetch(gatewayBase + dest.pathname, options);
      },
    });
    const finished = new EventEmitter();
    const key = (r, id) => [r.waba_id, r.phone_number_id, id].join("/");
    const finish = store.finishReceipt;
    store.finishReceipt = async (receipt, matched) => {
      await finish(receipt, matched);
      if (receipt.status.status === "delivered")
        finished.emit(key(receipt, receipt.status.id));
    };
    const errors = [];
    agent = createWhatsAppAgent({
      store,
      vault: credentials,
      transport: { configured: false },
      routeInbound: client.inbound,
      routeStatus: client.delivery,
      origin: "http://127.0.0.1",
      logger: (level, code) => errors.push({ level, code }),
    });
    server = createApp({
      whatsapp: agent,
      vault: credentials,
      service: {},
      origin: "http://127.0.0.1",
      password: randomBytes(32).toString("hex"),
      logger: () => {},
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const url =
      "http://127.0.0.1:" + server.address().port + "/webhooks/whatsapp-agent";
    timer = setInterval(() => {
      if (!relay)
        relay = agent.drainReceipts().finally(() => {
          relay = null;
        });
    }, 1000);
    const lookup = async (r, id) =>
      (
        await db.query(
          "SELECT received_at,provider_at,gateway_matched AS matched FROM zerai_channels.whatsapp_delivery_receipts WHERE waba_id=$1 AND phone_number_id=$2 AND provider_id=$3 AND status='delivered'",
          [r.waba_id, r.phone_number_id, id],
        )
      ).rows[0];
    return {
      url,
      errors,
      async post(route, value) {
        const raw = JSON.stringify({
          object: "whatsapp_business_account",
          entry: [
            {
              id: route.waba_id,
              changes: [
                {
                  field: "messages",
                  value: {
                    metadata: { phone_number_id: route.phone_number_id },
                    ...value,
                  },
                },
              ],
            },
          ],
        });
        const response = await fetch(url, {
          method: "POST",
          body: raw,
          headers: {
            "Content-Type": "application/json",
            "X-Hub-Signature-256":
              "sha256=" +
              createHmac("sha256", appSecret).update(raw).digest("hex"),
          },
        });
        assert.equal(response.status, 200);
        return response.json();
      },
      async waitDelivered(route, providerId) {
        const controller = new AbortController();
        const done = once(finished, key(route, providerId), {
          signal: controller.signal,
        });
        done.catch(() => {});
        const timeout = setTimeout(() => controller.abort(), 35000);
        try {
          let row = await lookup(route, providerId);
          if (row?.matched == null) {
            await done;
            row = await lookup(route, providerId);
          }
          assert.equal(
            row?.matched,
            true,
            "Canais could not match the delivered receipt to a gateway part",
          );
          return {
            received_at: row.received_at.toISOString(),
            provider_at: row.provider_at.toISOString(),
            matched: true,
          };
        } finally {
          clearTimeout(timeout);
          controller.abort();
        }
      },
      close,
    };
  } catch (error) {
    await close();
    throw error;
  }
}
