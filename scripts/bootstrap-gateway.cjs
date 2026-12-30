const fs = require("node:fs");
const crypto = require("node:crypto");

const base = "http://127.0.0.1:20128";
const model = "google/gemma-4-26b-a4b-it:free";
const expectedRoute = `openrouter/${model}`;
const providers = {
  openrouter: "OpenRouter",
  groq: "Groq",
  gemini: "Gemini",
};

async function request(path, { method = "GET", payload, cookie, token } = {}) {
  const headers = { Origin: base };
  if (payload !== undefined) headers["Content-Type"] = "application/json";
  if (cookie) headers.Cookie = cookie;
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(base + path, {
    method, headers, redirect: "error", signal: AbortSignal.timeout(20000),
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  if (!response.ok) {
    await response.body?.cancel();
    const error = new Error(`${method} ${path.split("?")[0]} returned HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return {
    data: await response.json(),
    cookies: response.headers.getSetCookie(),
  };
}

async function usableToken(path, token, tolerateUnavailable = false) {
  if (!token) return false;
  try {
    await request(path, { token });
    return true;
  } catch (error) {
    if (error.status === 401 || error.status === 403) return false;
    if (tolerateUnavailable && (!error.status || error.status >= 500)) return true;
    throw error;
  }
}

async function registerLlamaFallback(model, credentials) {
  const routes = await registerLocalModels({
    name: "SuperHarry2 llama.cpp fallback", prefix: "superharry-local",
    baseUrl: "http://host.docker.internal:18084/v1",
  }, [{...model, available: true, timeoutMs: 600000}], credentials);
  if (!routes[model.name]) throw new Error("The llama.cpp fallback is missing from the gateway catalog.");
  return routes;
}

async function registerLlamaVision(model, credentials) {
  if (!model?.name) return {};
  const routes = await registerLocalModels({
    name: "SuperHarry2 local vision",
    prefix: "superharry-vision",
    baseUrl: "http://host.docker.internal:18085/v1",
  }, [{
    name: model.name,
    available: true,
    contextWindow: model.contextWindow,
    timeoutMs: 600000,
  }], credentials);
  if (!routes[model.name]) throw new Error("The local vision route is missing from the gateway catalog.");
  return routes;
}

async function registerLocalModels({name, prefix, baseUrl}, models, {cookie, inference, management}) {
  const routes = {};
  for (const model of models) {
    if (!model?.available || !model?.name) continue;
    const modelName = model.name;

    const nodesResponse = await request("/api/provider-nodes", { token: management });
    const nodes = Array.isArray(nodesResponse.data.nodes) ? nodesResponse.data.nodes : [];
    let node = nodes.find((item) => item.name === name);
    if (node && (node.prefix !== prefix || node.baseUrl !== baseUrl || node.apiType !== "chat")) {
      throw new Error("The existing local provider node has a different configuration.");
    }
    if (!node) {
      const created = await request("/api/provider-nodes", {
        method: "POST", token: management,
        payload: {name, prefix, type: "openai-compatible", apiType: "chat", baseUrl},
      });
      node = created.data.node;
    }
    if (!node?.id) throw new Error("OmniRoute did not return the local provider node.");

    const providersResponse = await request("/api/providers", { token: management });
    const connections = Array.isArray(providersResponse.data.connections) ? providersResponse.data.connections : [];
    let connection = connections.find((item) => item.provider === node.id);
    if (!connection) {
      // OmniRoute 3.8.53 requires a credential record for keyless compatible nodes.
      const created = await request("/api/providers", {
        method: "POST", cookie, payload: {
          provider: node.id, name,
          apiKey: `local-${crypto.randomUUID()}`,
        },
      });
      connection = created.data.connection;
    }
    if (!connection?.id) throw new Error("OmniRoute did not return the local provider connection.");
    if (prefix === "superharry-local" && model.timeoutMs && connection.name === "SuperHarry2 local Ollama") {
      await request(`/api/providers/${encodeURIComponent(connection.id)}`, {
        method: "PUT", cookie, payload: {name},
      });
    }
    if (model.timeoutMs && !(connection.providerSpecificData?.timeoutMs >= model.timeoutMs)) {
      const updated = await request(`/api/providers/${encodeURIComponent(connection.id)}`, {
        method: "PUT", cookie, payload: {providerSpecificData: {timeoutMs: model.timeoutMs}},
      });
      if (updated.data.connection?.providerSpecificData?.timeoutMs !== model.timeoutMs) {
        throw new Error("OmniRoute did not apply the local provider timeout.");
      }
    }


    const customModels = await request(`/api/provider-models?provider=${encodeURIComponent(node.id)}`, { token: management });
    const knownModels = Array.isArray(customModels.data.models) ? customModels.data.models : [];
    if (!knownModels.some((item) => item.id === modelName)) {
      await request("/api/provider-models", {
        method: "POST", token: management,
        payload: {provider: node.id, modelId: modelName, modelName, isFree: false},
      });
    }
    if (model.contextWindow) {
      await request("/api/provider-models", {
        method: "PUT", token: management,
        payload: {provider: node.id, modelId: modelName, contextWindowOverride: model.contextWindow},
      });
    }
    for (let attempt = 0; attempt < 10; attempt++) {
      try {
        const models = await request("/v1/models", { token: inference });
        const id = `${prefix}/${modelName}`;
        if (models.data.data.some((item) => item.id === id)) {
          routes[modelName] = id;
          break;
        }
      } catch {
        // The connection test and model catalog refresh run asynchronously.
      }
      if (attempt < 9) await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
  return routes;
}

async function bootstrap(input) {
  const login = await request("/api/auth/login", {
    method: "POST", payload: { password: input.password },
  });
  const cookie = login.cookies.find((value) => value.startsWith("auth_token="))?.split(";")[0];
  if (!cookie) throw new Error("OmniRoute did not issue a bootstrap session.");

  if (input.doryTrial || input.llamaOnly || input.llamaCppModel || input.llamaVisionModel) {
    if (!input.inference || !input.management || input.inference === input.management) {
      throw new Error("Provision the gateway credentials before adding the llama.cpp model.");
    }
    const credentials = {cookie, inference: input.inference, management: input.management};
    if (input.doryTrial) {
      const name = "dory2-4b-English-only";
      const names = [name, ...[1, 3, 4].map(count => `${name}-loops-${count}`)];
      const endpoint = "http://host.docker.internal:18087/v1";
      const probe = await fetch(endpoint + "/models", {signal: AbortSignal.timeout(10000)});
      const ids = probe.ok ? (await probe.json()).data.map(item => item.id) : [];
      if (!names.every(id => ids.includes(id))) {
        throw new Error("Dory trial server unavailable.");
      }
      const routes = await registerLocalModels({
        name: "SuperHarry2 Dory trial", prefix: "superharry-dory", baseUrl: endpoint,
      }, names.map(name => ({name, available: true, contextWindow: 16384, timeoutMs: 600000})), credentials);
      if (!names.every(id => routes[id])) throw new Error("Dory trial route missing from the gateway catalog.");
      return {localRoute: routes[name]};
    }
    const routes = input.llamaCppModel ? await registerLocalModels({
      name: "SuperHarry2 llama.cpp", prefix: "superharry-llama",
      baseUrl: "http://host.docker.internal:18084/v1",
    }, [{
      name: input.llamaCppModel, available: true, contextWindow: input.llamaCppContextWindow,
      timeoutMs: input.llamaCppModel.startsWith("qwen4:") ? 600000 : undefined,
    }], credentials) : {};
    const fallback = input.llamaFallback ? await registerLlamaFallback(input.llamaFallback, credentials) : {};
    const vision = input.llamaVisionModel ? await registerLlamaVision({
      name: input.llamaVisionModel,
      contextWindow: input.llamaVisionContextWindow,
    }, credentials) : {};
    return {
      localRoute: input.llamaCppModel ? routes[input.llamaCppModel] : fallback[input.llamaFallback?.name],
      visionRoute: input.llamaVisionModel ? vision[input.llamaVisionModel] : "",
    };
  }

  let inference = input.inference;
  if (!(await usableToken("/v1/models", inference, true))) {
    const created = await request("/api/keys", {
      method: "POST", cookie, payload: { name: "SuperHarry2 inference", scopes: ["inference"] },
    });
    inference = created.data.key;
  }
  let management = input.management;
  if (!(await usableToken("/api/providers", management))) {
    const created = await request("/api/cli/tokens", {
      method: "POST", cookie, payload: { name: "SuperHarry2 model management", scope: "write" },
    });
    management = created.data.token;
  }
  if (!inference || !management || inference === management) {
    throw new Error("OmniRoute did not produce two separate credentials.");
  }
  if (await usableToken("/api/providers", inference)) {
    throw new Error("The inference credential unexpectedly authorizes management.");
  }

  const credentials = {cookie, inference, management};
  const provisioning = {};
  const { data } = await request("/api/providers", { cookie });
  for (const [provider, name] of Object.entries(providers)) {
    const existing = data.connections.some((item) => item.provider === provider);
    const apiKey = input.providers?.[provider];
    try {
      if (!existing && apiKey) {
        await request("/api/providers", {
          method: "POST", cookie, payload: { provider, name, apiKey },
        });
      }
      provisioning[provider] = existing ? "preserved" : apiKey ? "configured" : "no-key";
    } catch (error) {
      provisioning[provider] = error.status ? `http-${error.status}` : "unavailable";
    }
  }
  if (["configured", "preserved"].includes(provisioning.openrouter)) {
    try {
      const catalog = await request("/api/provider-models?provider=openrouter", { token: management });
      if (!catalog.data.models.some((item) => item.id === model)) {
        await request("/api/provider-models", {
          method: "POST", token: management,
          payload: {
            provider: "openrouter", modelId: model,
            modelName: "Gemma 4 26B A4B Free", isFree: true,
          },
        });
      }
    } catch (error) {
      provisioning.freeModel = error.status ? `http-${error.status}` : "unavailable";
    }
  }

  let route = expectedRoute;
  let verified = false;
  if (["configured", "preserved"].includes(provisioning.openrouter)) {
    for (let attempt = 0; attempt < 5; attempt++) {
      try {
        const { data } = await request("/v1/models", { token: inference });
        const match = data.data.find((item) => item.id === expectedRoute);
        if (match) {
          route = match.id;
          verified = true;
          break;
        }
      } catch {
        // The catalog may be temporarily unavailable after startup.
      }
      if (attempt < 4) await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
  const ollamaModels = Array.isArray(input.ollama?.models)
    ? input.ollama.models
    : input.ollama?.model
      ? [{name: input.ollama.model, available: input.ollama.available}]
      : [];
  const localRoutes = input.llamaFallback ? await registerLlamaFallback(input.llamaFallback, credentials) : await registerLocalModels({
    name: "SuperHarry2 Ollama", prefix: "superharry-local",
    baseUrl: "http://host.docker.internal:11434/v1",
  }, ollamaModels, credentials);
  const visionRoutes = input.llamaVisionModel ? await registerLlamaVision({
    name: input.llamaVisionModel,
    contextWindow: input.llamaVisionContextWindow,
  }, credentials) : {};
  const visionRoute = input.llamaVisionModel ? visionRoutes[input.llamaVisionModel] || "" : "";
  const fallbackModel = input.llamaFallback?.name || input.ollama?.model || "";
  const localRoute = localRoutes[fallbackModel] || "";
  provisioning.ollama = input.ollama?.model
    ? (localRoute ? "ready" : (input.ollama?.available ? "route-unavailable" : "unavailable"))
    : "not-configured";
  if (input.llamaFallback) provisioning.llamaCpp = "ready";
  const autoTargets = [
    ...(verified ? [route] : []),
    ...(localRoute ? [localRoute] : []),
  ];
  let autoRoute = "";
  if (autoTargets.length) {
    const name = "superharry-auto";
    const combosResponse = await request("/api/combos", { token: management });
    const combos = Array.isArray(combosResponse.data.combos) ? combosResponse.data.combos : [];
    const existing = combos.find((item) => item.name === name);
    const expected = { name, displayName: "SuperHarry2 Auto", models: autoTargets, strategy: "priority",
      config: { maxRetries: 0, zeroLatencyOptimizationsEnabled: false, reasoningTransportFallback: "drop" } };
    if (existing) {
      const actualTargets = Array.isArray(existing.models) ? existing.models.map((item) => typeof item === "string" ? item : item.model) : [];
      if (JSON.stringify(actualTargets) !== JSON.stringify(autoTargets) || existing.strategy !== "priority"
          || existing.config?.zeroLatencyOptimizationsEnabled !== false || existing.config?.maxRetries !== 0
          || existing.config?.reasoningTransportFallback !== "drop" || existing.isActive === false) {
        await request(`/api/combos/${encodeURIComponent(existing.id)}`, {method: "PUT", token: management, payload: expected});
      }
    } else {
      await request("/api/combos", { method: "POST", token: management, payload: expected });
    }
    for (let attempt = 0; attempt < 10; attempt++) {
      try {
        const models = await request("/v1/models", { token: inference });
        if (models.data.data.some((item) => item.id === name)) { autoRoute = name; break; }
      } catch {
        // The combo catalog may refresh asynchronously after a write.
      }
      if (attempt < 9) await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
  return { inference, management, provisioning, route, verified, localRoute, localRoutes, visionRoute, autoRoute, autoTargets };
}

bootstrap(JSON.parse(fs.readFileSync(0, "utf8"))).then(
  (result) => process.stdout.write(JSON.stringify(result)),
  (error) => {
    process.stderr.write(error.status ? error.message : "OmniRoute bootstrap failed.");
    process.exitCode = 1;
  },
);
