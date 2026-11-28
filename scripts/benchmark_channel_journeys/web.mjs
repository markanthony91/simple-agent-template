import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { once } from "node:events";

async function assertPixSummary(page, confirmed) {
  const summaries = page.locator(".markdown-content").filter({
    hasText: "Resumo da sua negociação",
  });
  const preview = summaries.filter({ hasText: "Para fechar nestas condições" });
  await preview.waitFor({ timeout: 12000 });
  assert.ok(!(await preview.innerText()).includes("Código dummy:"));
  if (confirmed) await summaries.filter({ hasText: "Código dummy:" }).waitFor({ timeout: 12000 });
  assert.equal(await summaries.count(), confirmed ? 2 : 1);
  const text = await summaries.nth(confirmed ? 1 : 0).innerText();
  const parts = [
    "Valor da dívida:",
    "Valor final:",
    "Forma de pagamento: À vista",
    "Método: PIX",
  ];
  if (confirmed) parts.push(
    "Código dummy:",
    "Esta simulação não gera cobrança nem pagamento real.",
    "Para concluir, informe o e-mail",
  );
  for (const part of parts) assert.ok(text.includes(part), "incomplete_pix_summary");
}

export async function startWeb(c) {
  const token = "a".repeat(64),
    email = "operator@example.test";
  const wallet = createServer((req, res) => {
    res.setHeader("Content-Type", "application/json");
    if (req.headers.authorization !== "Bearer " + token) {
      res.writeHead(403);
      return res.end("{}");
    }
    if (req.url === "/api/playground/v1/portfolios") {
      return res.end(
        JSON.stringify({
          portfolios: c.routes.map((r, i) => ({
            scope_id: r.scope_id,
            tenant_name: "Laboratório",
            portfolio_name: "Carteira " + i,
            assistant_name: "Teste",
            runtime_assistant_id: r.assistant_id,
          })),
        }),
      );
    }
    if (
      req.method === "GET" &&
      /^\/api\/playground\/v1\/portfolios\/\d+\/web-reminders\/[a-z0-9-]+$/.test(
        req.url,
      )
    )
      return res.end(JSON.stringify({ message_ids: [] }));
    res.writeHead(404);
    res.end("{}");
  });
  wallet.listen(0, "127.0.0.1");
  await once(wallet, "listening");
  const app = spawn(
    process.execPath,
    ["node_modules/next/dist/bin/next", "start", "-H", "127.0.0.1", "-p", "0"],
    {
      cwd: c.playground,
      env: {
        PATH: process.env.PATH,
        HOME: process.env.HOME,
        NEXT_TELEMETRY_DISABLED: "1",
        PLAYGROUND_ONLY: "true",
        PLAYGROUND_ALLOWED_EMAILS: email + ",operator2@example.test",
        PLAYGROUND_COOKIE_SECRET: "synthetic-cookie-secret-0123456789abcdef",
        PLAYGROUND_REDIS_URL: c.redis,
        PLAYGROUND_API_TOKEN: token,
        CHANNEL_CONSOLE_URL: "http://127.0.0.1:" + wallet.address().port,
        HOMOLOGATION_LANGGRAPH_API_URL: c.runtime,
        HOMOLOGATION_LANGGRAPH_API_KEY: c.key,
        LANGGRAPH_API_URL: c.runtime,
      },
      stdio: ["ignore", "pipe", "inherit"],
    },
  );
  try {
    const base = await new Promise((resolve, reject) => {
      const timeout = setTimeout(
        () => reject(Error("playground_start_timeout")),
        20000,
      );
      let out = "";
      app.once("exit", () => {
        clearTimeout(timeout);
        reject(Error("playground_exit"));
      });
      app.stdout.on("data", (chunk) => {
        out += chunk;
        const match = /http:\/\/(?:localhost|127\.0\.0\.1):(\d+)/.exec(out);
        if (match && out.includes("Ready")) {
          clearTimeout(timeout);
          resolve("http://localhost:" + match[1]);
        }
      });
    });
    const { chromium } = createRequire(c.playground + "/package.json")(
      "@playwright/test",
    );
    const browser = await chromium.launch({ headless: true });
    return {
      async open(r) {
        const mac = (s) =>
          createHmac("sha256", Buffer.from(token, "hex"))
            .update(s)
            .digest("hex");
        const payload = Buffer.from(
          JSON.stringify({
            expires_at: Date.now() + 60000,
            nonce: randomBytes(24).toString("hex"),
            scope_id: r.scope_id,
            operator_mac: mac("operator:" + email),
          }),
        ).toString("base64url");
        const response = await fetch(
          base +
            "/api/portfolio/launch?ticket=" +
            payload +
            "." +
            mac("zerai-playground-launch:" + payload),
          { redirect: "manual" },
        );
        assert.equal(response.status, 303);
        const cookie = response.headers.get("set-cookie").split(";")[0];
        const context = await browser.newContext({
          viewport: { width: 1300, height: 960 },
        });
        const page = await context.newPage();
        page.on("response", (r) => {
          if (r.status() >= 400)
            console.error(
              "local browser",
              r.status(),
              new URL(r.url()).pathname,
            );
        });
        try {
          const pos = cookie.indexOf("=");
          await context.addCookies([
            {
              name: cookie.slice(0, pos),
              value: cookie.slice(pos + 1),
              url: base,
            },
          ]);
          await page.goto(base + "/?scope_id=" + r.scope_id);
          await page
            .getByLabel("Carteira", { exact: true })
            .waitFor({ timeout: 12000 });
          return {
            close: () => context.close(),
            async verifyPixHistory() {
              await page.reload({ waitUntil: "domcontentloaded", timeout: 20000 });
              await assertPixSummary(page, true);
            },
            async turn(q, expected) {
              const field = page.getByPlaceholder("Type your message...");
              await field.fill(q);
              await page.evaluate(
                ({ expected }) => {
                  window.labFirst = null;
                  const baseline = new Set(
                    document.querySelectorAll(".markdown-content"),
                  );
                  document.addEventListener(
                    "submit",
                    () => {
                      const start = performance.now();
                      const tick = () => {
                        const hit = [
                          ...document.querySelectorAll(".markdown-content"),
                        ].find((el) => {
                          const box = el.getBoundingClientRect();
                          return (
                            !baseline.has(el) &&
                            box.width > 0 &&
                            box.height > 0 &&
                            box.bottom > 0 &&
                            box.top < innerHeight &&
                            el.checkVisibility() &&
                            el.innerText.toLowerCase().includes(expected)
                          );
                        });
                        if (hit)
                          requestAnimationFrame(() => {
                            window.labFirst = performance.now() - start;
                          });
                        else requestAnimationFrame(tick);
                      };
                      requestAnimationFrame(tick);
                    },
                    { once: true, capture: true },
                  );
                },
                { expected },
              );
              await field.press("Enter");
              try {
                await page.waitForFunction(
                  () => Number.isFinite(window.labFirst),
                  null,
                  { timeout: 30000 },
                );
              } catch (error) {
                if (error.name !== "TimeoutError") throw error;
                const reason = await page.evaluate((expected) => {
                  const hits = [
                    ...document.querySelectorAll(".markdown-content"),
                  ].filter((el) =>
                    el.innerText.toLowerCase().includes(expected),
                  );
                  if (!hits.length) return "missing_from_dom";
                  if (
                    hits.every((el) => {
                      const r = el.getBoundingClientRect();
                      return r.bottom <= 0 || r.top >= innerHeight;
                    })
                  )
                    return "outside_viewport";
                  return "visible_transition_unconfirmed";
                }, expected);
                throw Error("web_timeout_" + reason);
              }
              const elapsed = await page.evaluate(() => window.labFirst);
              await page
                .getByRole("button", { name: "Send", exact: true })
                .waitFor({ timeout: 25000 });
              if (expected === "para fechar nestas condições") await assertPixSummary(page, false);
              if (expected === "código dummy:") await assertPixSummary(page, true);
              return elapsed;
            },
          };
        } catch (e) {
          await context.close();
          throw e;
        }
      },
      async close() {
        await browser.close();
        app.kill();
        wallet.close();
      },
    };
  } catch (e) {
    app.kill();
    wallet.close();
    throw e;
  }
}
