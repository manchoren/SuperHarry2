const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

test("Qwen vision route is local-only and separate from chat fallback", async () => {
  const model = "qwen3.5:4b";
  const input = {
    password: "test",
    inference: "inference",
    management: "management",
    llamaVisionModel: model,
    llamaVisionContextWindow: 8192,
  };
  const node = {
    id: "vision-node",
    name: "SuperHarry2 local vision",
    prefix: "superharry-vision",
    apiType: "chat",
    baseUrl: "http://host.docker.internal:18085/v1",
  };
  const responses = new Map([
    ["/api/auth/login", {}],
    ["/api/provider-nodes", { nodes: [node] }],
    ["/api/providers", { connections: [{ id: "vision-connection", provider: node.id }] }],
    ["/api/providers/vision-connection", { connection: { providerSpecificData: { timeoutMs: 600000 } } }],
    ["/api/provider-models?provider=vision-node", { models: [{ id: model }] }],
    ["/api/provider-models", {}],
    ["/v1/models", { data: [{ id: `superharry-vision/${model}` }] }],
  ]);
  const result = await new Promise((resolve, reject) => {
    vm.runInNewContext(fs.readFileSync(require.resolve("../scripts/bootstrap-gateway.cjs"), "utf8"), {
      require: (name) => name === "node:fs" ? { readFileSync: () => JSON.stringify(input) } : require(name),
      AbortSignal,
      fetch: async (url, options) => {
        const { pathname, search } = new URL(url);
        const path = pathname + search;
        assert.ok(responses.has(path), path);
        return {
          ok: true,
          headers: { getSetCookie: () => ["auth_token=fixture"] },
          json: async () => responses.get(path),
        };
      },
      process: {
        stdout: { write: (value) => resolve(JSON.parse(value)) },
        stderr: { write: (value) => reject(new Error(value)) },
      },
    });
  });
  assert.equal(result.visionRoute, `superharry-vision/${model}`);
  assert.equal(result.autoRoute, undefined);
});
