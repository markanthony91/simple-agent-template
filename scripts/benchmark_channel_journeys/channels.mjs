import assert from "node:assert/strict";
import { randomUUID, createHmac } from "node:crypto";
import { once } from "node:events";
import { readdir, readFile, writeFile, rename, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";
import { startReceipts } from "./receipts.mjs";
import { startWeb } from "./web.mjs";

let input = "";
for await (const chunk of process.stdin) input += chunk;
const c = JSON.parse(input);
assert.ok(c.socket.startsWith("/tmp/oss-runtime-lab-"));
assert.equal(new URL(c.runtime).hostname, "127.0.0.1");
const { Pool } = createRequire(c.gateway + "/package.json")("pg");
const pool = new Pool({
  host: c.socket,
  port: Number(c.port),
  user: "lab",
  database: "postgres",
  max: 8,
});
const moduleAt = (file) =>
  import(pathToFileURL(c.gateway + "/src/" + file + ".js"));
const [
  { createStore },
  { createApp },
  { createWorker, startWorkerPool },
  { createRuntimeTransport },
] = await Promise.all(["store", "app", "worker", "transport"].map(moduleAt));
const store = createStore(pool),
  secret = "0".repeat(32),
  encryptionKey = "a".repeat(64);
const channels = {
  resolve: async (w, p, s) =>
    c.routes.find(
      (r) => r.waba_id === w && r.phone_number_id === p && r.scope_id === s,
    ),
};
const runtime = createRuntimeTransport({
  targets: { homologation: { url: c.runtime, apiKey: c.key } },
});
const waiting = new Map(),
  samples = [],
  errors = [],
  callbacks = new Set();
let app, base, workers, web, receipts, sampler, sampling;
const token = "c".repeat(64);
const peaks = {
  gateway_pending: 0,
  runtime_queued: 0,
  runtime_running: 0,
  connections: 0,
};
let providerParts = 0;
let webPixAfterReload = 0;
const meta = {
  async send(route, input, part) {
    const providerId = "wamid.lab." + randomUUID();
    providerParts++;
    await sleep(30);
    const rec = waiting.get(input.message_id);
    const cb = (async () => {
      await sleep(120);
      await receipts.post(route, {
        statuses: [
          {
            id: providerId,
            status: "delivered",
            timestamp: String(Math.floor(Date.now() / 1000)),
            biz_opaque_callback_data: input.reference,
          },
        ],
      });
      const callbackAck = performance.now();

      if (rec && part.toLowerCase().includes(rec.expect))
        rec.resolve(callbackAck - rec.start);
      else if (rec) rec.last = part.slice(0, 140);
    })().catch((e) =>
      errors.push({ channel: "callback", error: e.message.slice(0, 150) }),
    );
    callbacks.add(cb);
    cb.finally(() => callbacks.delete(cb));
    return providerId;
  },
};
const stamp = () => String(Math.floor(Date.now() / 1000));
const channelFor = (i) =>
  i % 10 === Math.floor(i / 10) % 2 ? "web" : "whatsapp";
const started = { web: 0, whatsapp: 0 };
const journeyTurns = [
  ["Olá!", "olá"],
  ["Qual o dia do plantão?", null],
  ["Sou João da Silva, CPF de teste 12345678900.", "identidade confirmada"],
  ["Quero pagar à vista por PIX.", "para fechar nestas condições"],
  ["Confirmo o acordo", "código dummy:"],
];
async function journey(i, start) {
  const route = c.routes[i % 2],
    thread = c.threads[i],
    from = String(5511000000000 + i);
  const channel = channelFor(i);
  let browser;
  let turn = 0;
  try {
    await sleep(
      Math.max(0, start + (i * c.spread * 1000) / c.users - performance.now()),
    );
    if (channel === "web") browser = await web.open(route);
    else {
      const row = await store.syncRoute(route);
      const lane = createHmac("sha256", Buffer.from(encryptionKey, "hex"))
        .update([route.waba_id, route.phone_number_id, from].join(":"))
        .digest("hex");
      assert.ok(
        await store.reserveBinding({
          route: row,
          contactHash: lane,
          requestId: thread,
          threadId: thread,
        }),
      );
      assert.ok(await store.finishBinding(thread, "active"));
    }
    for (const [q, marker] of journeyTurns) {
      const expect = marker ?? (i % 2 ? "sexta" : "segunda");
      started[channel]++;
      let ms;
      if (browser) ms = await browser.turn(q, expect);
      else {
        const id = "lab." + randomUUID();
        let timer;
        const done = new Promise((resolve, reject) => {
          const item = { start: performance.now(), expect, resolve };
          waiting.set(id, item);
          timer = setTimeout(
            () => reject(Error("missing_valid_delivery " + (item.last ?? ""))),
            30000,
          );
        });
        done.catch(() => {});
        try {
          const result = await receipts.post(route, {
            messages: [
              { from, id, type: "text", timestamp: stamp(), text: { body: q } },
            ],
          });
          assert.equal(result.received, true);
          ms = await done;
        } finally {
          clearTimeout(timer);
          waiting.delete(id);
        }
      }
      samples.push({
        channel,
        turn,
        ms,
        window: Math.floor((performance.now() - start) / 300000),
      });
      turn++;
    }
    if (browser) {
      await browser.verifyPixHistory();
      webPixAfterReload++;
    }
  } catch (e) {
    errors.push({ channel, turn, error: e.message.slice(0, 220) });
  } finally {
    if (browser) await browser.close();
  }
}
function stats(rows) {
  const ms = rows.map((s) => s.ms).sort((a, b) => a - b);
  return {
    answered: ms.length,
    within_3s: ms.filter((v) => v <= 3000).length,
    p95_ms: ms.length ? Math.round(ms[Math.ceil(0.95 * ms.length) - 1]) : null,
  };
}
function reportChannels() {
  const counts = {};
  for (const channel of ["web", "whatsapp"]) {
    const rows = samples.filter((s) => s.channel === channel);
    const windows = [...new Set(rows.map((s) => s.window))]
      .sort((a, b) => a - b)
      .map((w) => ({
        window: w,
        ...stats(rows.filter((r) => r.window === w)),
      }));
    const planned =
      c.threads.filter((_, i) => channelFor(i) === channel).length * journeyTurns.length;
    const timely = rows.filter((r) => r.ms <= 3000).length;
    counts[channel] = {
      planned,
      started: started[channel],
      missing: planned - rows.length,
      timely_percentage: (100 * timely) / planned,
      meets_3s: timely * 100 >= 95 * planned,
      ...stats(rows),
      windows,
      by_turn: journeyTurns.map((_, t) => stats(rows.filter((r) => r.turn === t))),
    };
  }
  return counts;
}
try {
  for (const name of (await readdir(c.gateway + "/migrations"))
    .filter((v) => v.endsWith(".sql"))
    .sort())
    await pool.query(await readFile(c.gateway + "/migrations/" + name, "utf8"));
  workers = startWorkerPool({
    worker: createWorker({ store, runtime, channels, meta, encryptionKey }),
    concurrency: 4,
    onError: (e) =>
      errors.push({ channel: "worker", error: e.message.slice(0, 160) }),
  });
  app = createApp({
    store,
    channels,
    config: {
      appSecret: secret,
      verifyToken: "lab-verify",
      adminToken: "lab-admin",
      channelsToken: token,
      encryptionKey,
    },
    onQueued: workers.wake,
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  base = "http://127.0.0.1:" + app.address().port;
  receipts = await startReceipts(c, {
    gatewayBase: base,
    token,
    appSecret: secret,
  });
  web = await startWeb(c);
  const start = performance.now();
  let checkpoint = 0;
  const firstWaitMs = { gateway: null, runtime: null };
  async function observe() {
    try {
      const {
        rows: [row],
      } =
        await pool.query(`select (select count(*) from zerai_gateway.inbound_messages where status='pending') gateway_pending,
      count(*) filter(where status='queued') runtime_queued,count(*) filter(where status='running') runtime_running,
      extract(epoch from (clock_timestamp()-min(created_at) filter(where status='queued'))) * 1000 as oldest_runtime_ms,
      (select count(*) from pg_stat_activity where datname=current_database()) connections from langgraph.oss_runs`);
      for (const key of Object.keys(peaks))
        peaks[key] = Math.max(peaks[key], Number(row[key]));
      if (c.onDemandRuntime) {
        const gateway = await store.queueMetrics();
        const elapsed = Math.round(performance.now() - start);
        if (gateway.oldest_ready_ms >= 350) firstWaitMs.gateway ??= elapsed;
        if (Number(row.oldest_runtime_ms) >= 350) firstWaitMs.runtime ??= elapsed;
      }
      if (performance.now() - checkpoint >= 30000) {
        checkpoint = performance.now();
        await writeFile(
          c.output + ".partial.tmp",
          JSON.stringify({
            complete: false,
            elapsed_seconds: (checkpoint - start) / 1000,
            channels: reportChannels(),
            peaks,
            errors,
          }),
        );
        await rename(c.output + ".partial.tmp", c.output + ".partial");
      }
    } catch (e) {
      errors.push({ channel: "observer", error: e.message });
    }
  }
  sampler = setInterval(() => {
    if (!sampling)
      sampling = observe().finally(() => {
        sampling = null;
      });
  }, c.onDemandRuntime ? 100 : 2000);
  await Promise.all(c.threads.map((_, i) => journey(i, start)));
  await workers.stop();
  await Promise.all(callbacks);
  const receiptCounts = await receipts.reconcile(providerParts);
  if (
    receiptCounts.matched !== providerParts ||
    receiptCounts.recorded !== providerParts ||
    receiptCounts.unmatched
  )
    errors.push({
      channel: "callback",
      error: "incomplete_receipt_reconciliation",
    });
  clearInterval(sampler);
  await sampling;
  const counts = reportChannels();
  const states = (
    await pool.query(
      "select status,count(*)::int from zerai_gateway.inbound_messages group by status",
    )
  ).rows;
  await writeFile(
    c.output,
    JSON.stringify(
      {
        complete: true,
        conversations: c.users,
        turns_expected: c.users * journeyTurns.length,
        elapsed_seconds: (performance.now() - start) / 1000,
        channels: counts,
        web_pix_visible_after_reload: webPixAfterReload,
        gateway_states: states,
        ...(c.onDemandRuntime && { first_observed_350ms_wait_after_start_ms: firstWaitMs }),
        receipts: receiptCounts,
        peaks,
        errors,
      },
      null,
      2,
    ),
  );
  console.log(JSON.stringify({ counts, errors: errors.slice(0, 5) }));
  await rm(c.output + ".partial", { force: true });
  if (errors.length || samples.length !== c.users * journeyTurns.length) process.exitCode = 1;
  else if (!Object.values(counts).every((c) => c.meets_3s))
    process.exitCode = 2;
} finally {
  clearInterval(sampler);
  await sampling;
  try {
    if (workers) await workers.stop();
    await Promise.all(callbacks);
  } finally {
    const closed = await Promise.allSettled([web?.close(), receipts?.close()]);
    if (app?.listening) await new Promise((resolve) => app.close(resolve));
    await pool.end();
    const failed = closed.find((c) => c.status === "rejected");
    if (failed) throw failed.reason;
  }
}
