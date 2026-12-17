const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

test("Qwen provisioning requests a longer timeout only on its llama.cpp connection", async () => {
  const writes = [];
  const model = "qwen4:35b-a3b-ud-iq1_s";
  const provider = {
    id: "local-node", name: "SuperHarry2 llama.cpp", prefix: "superharry-llama",
    apiType: "chat", baseUrl: "http://host.docker.internal:18084/v1",
  };
  const input = { password: "test", inference: "inference", management: "management", llamaCppModel: model, llamaCppContextWindow: 65536 };
  const responses = new Map([
    ["/api/auth/login", {}],
    ["/api/provider-nodes", { nodes: [provider] }],
    ["/api/providers", { connections: [{ id: "local-connection", provider: provider.id, providerSpecificData: { timeoutMs: 240000 } }] }],
    ["/api/providers/local-connection", { connection: { providerSpecificData: { timeoutMs: 600000 } } }],
    ["/api/provider-models", {}],
    ["/api/provider-models?provider=local-node", { models: [{ id: model }] }],
    ["/v1/models", { data: [{ id: `superharry-llama/${model}` }] }],
  ]);
  const result = await new Promise((resolve, reject) => {
    vm.runInNewContext(fs.readFileSync(require.resolve("../scripts/bootstrap-gateway.cjs"), "utf8"), {
      require: (name) => name === "node:fs" ? { readFileSync: () => JSON.stringify(input) } : require(name),
      AbortSignal,
      fetch: async (url, options) => {
        const { pathname, search } = new URL(url);
        const path = pathname + search;
        if (options.method === "PUT") writes.push([path, JSON.parse(options.body)]);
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
  assert.equal(result.localRoute, `superharry-llama/${model}`);
  assert.deepEqual(writes, [
    ["/api/providers/local-connection", { providerSpecificData: { timeoutMs: 600000 } }],
    ["/api/provider-models", { provider: provider.id, modelId: model, contextWindowOverride: 65536 }],
  ]);
});
