const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

async function provisionLocalRoute(doryTrial = false) {
  const model = doryTrial ? "dory2-4b-English-only" : "qwen3.5:4b";
  const models = doryTrial ? [model, ...[1, 3, 4].map(n => `${model}-loops-${n}`)] : [model];
  const input = {
    password: "test",
    inference: "inference",
    management: "management",
    doryTrial,
    llamaVisionModel: doryTrial ? undefined : model,
    llamaVisionContextWindow: 8192,
  };
  const node = {
    id: "vision-node",
    name: doryTrial ? "SuperHarry2 Dory trial" : "SuperHarry2 local vision",
    prefix: doryTrial ? "superharry-dory" : "superharry-vision",
    apiType: "chat",
    baseUrl: doryTrial ? "http://host.docker.internal:18087/v1" : "http://host.docker.internal:18085/v1",
  };
  const responses = new Map([
    ["/api/auth/login", {}],
    ["/api/provider-nodes", { nodes: [node] }],
    ["/api/providers", { connections: [{ id: "vision-connection", provider: node.id }] }],
    ["/api/providers/vision-connection", { connection: { providerSpecificData: { timeoutMs: 600000 } } }],
    ["/api/provider-models?provider=vision-node", { models: [{ id: model }] }],
    ["/api/provider-models", {}],
    ["/v1/models", { data: models.map(id => ({id: `${node.prefix}/${id}`})) }],
  ]);
  const result = await new Promise((resolve, reject) => {
    vm.runInNewContext(fs.readFileSync(require.resolve("../scripts/bootstrap-gateway.cjs"), "utf8"), {
      require: (name) => name === "node:fs" ? { readFileSync: () => JSON.stringify(input) } : require(name),
      AbortSignal,
      fetch: async (url, options) => {
        if (doryTrial && url === node.baseUrl + "/models") {
          return {ok: true, json: async () => ({data: models.map(id => ({id}))})};
        }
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
  return result;
}

test("Qwen vision route is local-only and separate from chat fallback", async () => {
  const result = await provisionLocalRoute();
  assert.equal(result.visionRoute, "superharry-vision/qwen3.5:4b");
  assert.equal(result.autoRoute, undefined);
});

test("Dory advertises English only without changing automatic or vision routing", async () => {
  const result = await provisionLocalRoute(true);
  assert.deepEqual(result, {localRoute: "superharry-dory/dory2-4b-English-only"});
});
