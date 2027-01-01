const VIRTUAL = 'https://sg-llm.invalid/';
const GAMES = 'icon-distribution-service/a3b0aebf541fce4a';
const PARALLEL = 6;

const raw = (repo, path) => `https://raw.githubusercontent.com/${repo}/main/${path}`;
const virtual = path => VIRTUAL + path;
const modelBase = m => virtual(`models/${m.id}/resolve/main/`);

async function json(url, key) {
  const cache = await caches.open('sg-llm');
  try {
    const res = await fetch(url, { cache: 'no-cache' });
    if (!res.ok) throw new Error(`HTTP ${res.status} ${url}`);
    await cache.put(virtual(key), res.clone());
    return await res.json();
  } catch (error) {
    const saved = await cache.match(virtual(key));
    if (saved) return saved.json();
    throw error;
  }
}

function parts(model) {
  const files = model.files.map(f => ({
    from: f.path,
    to: modelBase(model) + f.name,
    bytes: f.bytes,
    gz: f.gz,
    cache: f.name === 'mlc-chat-config.json' ? 'webllm/config' : 'webllm/model'
  }));
  const lib = { from: model.lib.path, to: virtual(`lib/${model.lib.name}`), bytes: model.lib.bytes, gz: model.lib.gz, cache: 'webllm/wasm' };
  return [...files, lib];
}

async function seed(repo, list, onProgress, signal) {
  const total = list.reduce((n, p) => n + p.bytes, 0);
  const queue = [...list];
  let done = 0;
  const worker = async () => {
    for (let part = queue.shift(); part; part = queue.shift()) {
      const cache = await caches.open(part.cache);
      if (!(await cache.match(part.to))) {
        for (let attempt = 0; ; attempt++) {
          try {
            const res = await fetch(raw(repo, part.from), { signal });
            if (!res.ok) throw new Error(`HTTP ${res.status} ${part.from}`);
            await cache.put(part.to, part.gz ? new Response(res.body.pipeThrough(new DecompressionStream('gzip'))) : res);
            break;
          } catch (error) {
            if (attempt === 3 || signal?.aborted) throw error;
            await new Promise(r => setTimeout(r, 1000 * 2 ** attempt));
          }
        }
      }
      done += part.bytes;
      onProgress?.(done / total);
    }
  };
  await Promise.all(Array.from({ length: PARALLEL }, worker));
}

export async function createLLM({ games = GAMES, upgrade = true, onStatus = () => {} } = {}) {
  if (!navigator.gpu) throw new Error('WebGPU is not available');
  const adapter = await navigator.gpu.requestAdapter();
  if (!adapter) throw new Error('No WebGPU adapter');

  const forward = await json(raw(games, 'llm/forward.json'), 'forward.json');
  const repo = forward.repo;
  const manifest = await json(raw(repo, 'manifest.json'), 'manifest.json');
  const f16 = adapter.features.has('shader-f16');
  const first = manifest.models[f16 ? 'fast' : 'compat'];
  const big = manifest.models.smart;
  const wantsBig = upgrade && f16 && !navigator.connection?.saveData && (navigator.deviceMemory ?? 8) >= 4;
  const stop = new AbortController();

  const runtimeKey = virtual(manifest.runtime.path);
  await seed(repo, [
    { from: manifest.runtime.path, to: runtimeKey, bytes: manifest.runtime.bytes, gz: manifest.runtime.gz, cache: 'sg-llm' },
    ...parts(first)
  ], p => onStatus({ stage: 'download', progress: p }), stop.signal);

  const source = await (await (await caches.open('sg-llm')).match(runtimeKey)).blob();
  const runtimeUrl = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
  const { CreateWebWorkerMLCEngine } = await import(runtimeUrl);
  const workerUrl = URL.createObjectURL(new Blob([
    `import { WebWorkerMLCEngineHandler } from ${JSON.stringify(runtimeUrl)};
const handler = new WebWorkerMLCEngineHandler();
self.onmessage = message => handler.onmessage(message);`
  ], { type: 'text/javascript' }));
  const worker = new Worker(workerUrl, { type: 'module' });

  const appConfig = {
    model_list: Object.values(manifest.models).map(m => ({
      model: modelBase(m),
      model_id: m.id,
      model_lib: virtual(`lib/${m.lib.name}`),
      required_features: m.features,
      overrides: { context_window_size: 2048 }
    }))
  };

  let current = first;
  const engine = await CreateWebWorkerMLCEngine(worker, first.id, {
    appConfig,
    initProgressCallback: r => onStatus({ stage: 'load', progress: r.progress })
  });
  onStatus({ stage: 'ready', model: current.id });

  let lane = Promise.resolve();
  const exclusive = task => {
    const run = lane.then(task);
    lane = run.catch(() => {});
    return run;
  };

  const upgraded = !wantsBig ? Promise.resolve(false) : seed(repo, parts(big), p => onStatus({ stage: 'upgrade', progress: p }), stop.signal)
    .then(() => new Promise(r => (window.requestIdleCallback || setTimeout)(r)))
    .then(() => exclusive(async () => {
      if (stop.signal.aborted) return false;
      try {
        await engine.reload(big.id);
        current = big;
      } catch (error) {
        console.warn('sg-llm upgrade failed', error);
        await engine.reload(first.id);
      }
      onStatus({ stage: 'ready', model: current.id });
      return current === big;
    }))
    .catch(error => {
      console.warn('sg-llm upgrade skipped', error);
      return false;
    });

  return {
    upgraded,
    get model() { return current.id; },
    chat(messages, { onToken, maxTokens = 512, temperature = 0.6 } = {}) {
      return exclusive(async () => {
        const request = { messages, max_tokens: maxTokens, temperature, stream: true };
        if (current === big) request.extra_body = { enable_thinking: false };
        let text = '';
        for await (const chunk of await engine.chat.completions.create(request)) {
          const token = chunk.choices[0]?.delta?.content || '';
          if (!token) continue;
          text += token;
          onToken?.(token, text);
        }
        return text.replace(/<think>[\s\S]*?<\/think>\s*/g, '');
      });
    },
    stop() { engine.interruptGenerate(); },
    async destroy() {
      stop.abort();
      engine.interruptGenerate();
      await exclusive(() => engine.unload());
      worker.terminate();
      URL.revokeObjectURL(workerUrl);
      URL.revokeObjectURL(runtimeUrl);
    }
  };
}
