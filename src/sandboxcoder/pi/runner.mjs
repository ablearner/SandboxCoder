// Trusted control process. Every model-visible tool is a Python/Docker proxy.
import { once } from 'node:events';
import { nativeTools } from './native_tools.mjs';
import {
  createAgentSession, createExtensionRuntime, ModelRuntime,
  SessionManager, SettingsManager,
} from '@earendil-works/pi-coding-agent';

let session, started = false, failure;
const pending = new Map();
let buffer = '', sequence = 0;
async function send(record) {
  if (!process.stdout.write(JSON.stringify(record) + '\n')) await once(process.stdout, 'drain');
}
function fail(code) { failure ||= code; return new Error(code); }
function proxy(name, args, signal, onData, type = 'tool') {
  if (failure || signal?.aborted) throw fail(failure || 'agent_cancelled');
  const id = String(++sequence);
  return new Promise((resolve, reject) => {
    const cancel = () => { pending.delete(id); reject(fail('agent_cancelled')); };
    signal?.addEventListener('abort', cancel, { once: true });
    pending.set(id, {
      resolve: value => { signal?.removeEventListener('abort', cancel); resolve(value); },
      reject, onData,
    });
    send({ type, id, name, args }).catch(reject);
  });
}

async function main(config) {
  const calls = [];
  let totalTokens = 0;
  const modelRuntime = await ModelRuntime.create({
    credentials: {
      async read() { return undefined; }, async list() { return []; },
      async modify() { throw new Error('Credential persistence is disabled'); },
      async delete() {},
    }, modelsPath: null,
    modelsStorePath: `${process.cwd()}/model-cache.json`,
    refreshOnCreate: false, allowModelNetwork: false,
  });
  modelRuntime.registerProvider('sandboxcoder', {
    api: 'openai-completions', baseUrl: config.base_url, apiKey: config.api_key,
    models: [{ id: config.model, name: config.model, reasoning: false, input: ['text'],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 65536, maxTokens: 8192,
      compat: { supportsDeveloperRole: false, maxTokensField: 'max_tokens' },
    }],
  });
  const originalStream = modelRuntime.streamSimple.bind(modelRuntime);
  modelRuntime.streamSimple = (model, context, options = {}) => {
    if (failure) throw new Error(failure);
    if (calls.length >= config.step_limit) throw fail('agent_step_limit_exceeded');
    if (totalTokens >= config.token_limit) throw fail('model_token_budget_exceeded');
    const row = { model: config.model, host: new URL(config.base_url).hostname, status: null };
    calls.push(row);
    const start = Date.now();
    const stream = originalStream(model, context, {
      ...options, temperature: 0.1, maxTokens: Math.min(8192, config.token_limit - totalTokens),
      timeoutMs: 45000, maxRetries: 0,
      onProviderStreamEvent: async (chunk, model) => {
        if (chunk?.usage) {
          const { prompt_tokens: input, completion_tokens: output, total_tokens: total } = chunk.usage;
          if (!Number.isSafeInteger(input) || input < 0
            || !Number.isSafeInteger(output) || output < 0
            || !Number.isSafeInteger(input + output)
            || (total !== undefined && total !== input + output)) {
            throw fail('model_usage_invalid');
          }
          for (const key of ['prompt_tokens', 'completion_tokens', 'total_tokens',
            'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens']) {
            const value = chunk.usage[key];
            if (value !== undefined && (!Number.isSafeInteger(value) || value < 0)) {
              throw fail('model_usage_invalid');
            }
          }
        }
        await options.onProviderStreamEvent?.(chunk, model);
      },
      onResponse: async (response, model) => {
        row.status = response.status;
        await options.onResponse?.(response, model);
      },
      onPayload: async (payload, model) => {
        const adjusted = await options.onPayload?.(payload, model) ?? payload;
        if (JSON.stringify(adjusted).length > 300000) throw fail('model_context_limit_exceeded');
        if (new URL(config.base_url).hostname === 'api.deepseek.com') {
          adjusted.thinking = { type: 'disabled' };
        }
        adjusted.parallel_tool_calls = false;
        return adjusted;
      },
    });
    // All model requests, including compaction, pass through this accounting boundary.
    let result;
    return {
      [Symbol.asyncIterator]: () => stream[Symbol.asyncIterator](),
      result: () => result ??= stream.result().then(async message => {
        const usage = message.usage || {};
        const count = usage.totalTokens ?? ((usage.input || 0) + (usage.output || 0)
          + (usage.cacheRead || 0) + (usage.cacheWrite || 0));
        if (message.stopReason !== 'error' && message.stopReason !== 'aborted'
          && (!Number.isSafeInteger(count) || count <= 0
            || ['input', 'output', 'cacheRead', 'cacheWrite'].some(key =>
              !Number.isSafeInteger(usage[key] ?? 0) || (usage[key] ?? 0) < 0))) {
          throw fail('model_usage_invalid');
        }
        row.usage = { total_tokens: count, prompt_tokens: (usage.input || 0)
          + (usage.cacheRead || 0) + (usage.cacheWrite || 0), completion_tokens: usage.output || 0 };
        row.seconds = (Date.now() - start) / 1000;
        totalTokens += count;
        await send({ type: 'event', kind: 'model.call', payload: row });
        if (totalTokens > config.token_limit) throw fail('model_token_budget_exceeded');
        return message;
      }),
    };
  };
  modelRuntime.completeSimple = async (model, context, options) =>
    modelRuntime.streamSimple(model, context, options).result();
  const loader = {
    getExtensions: () => ({ extensions: [], errors: [], runtime: createExtensionRuntime() }),
    getSkills: () => ({ skills: [], diagnostics: [] }),
    getPrompts: () => ({ prompts: [], diagnostics: [] }),
    getThemes: () => ({ themes: [], diagnostics: [] }),
    getAgentsFiles: () => ({ agentsFiles: [] }),
    getSystemPrompt: () => config.system,
    getSystemPromptSource: () => undefined,
    getAppendSystemPrompt: () => [], getAppendSystemPromptSources: () => [],
    extendResources() {}, async reload() {},
  };
  const checkBudget = () => {
    if (failure) throw new Error(failure);
    if (totalTokens >= config.token_limit) throw fail('model_token_budget_exceeded');
  };
  const customTools = config.native_mode ? nativeTools(
    config.native_mode,
    (name, args, signal, onData) => proxy(name, args, signal, onData, 'operation'),
    (kind, payload) => send({ type: 'event', kind, payload }), checkBudget,
  ) : config.tools.map(tool => ({
    ...tool, label: tool.name,
    async execute(_id, args, signal) {
      if (totalTokens >= config.token_limit) throw fail('model_token_budget_exceeded');
      const result = await proxy(tool.name, args, signal);
      return { content: [{ type: 'text', text: JSON.stringify(result) }], details: {},
        isError: Boolean(result.error) };
    },
  }));
  ({ session } = await createAgentSession({
    cwd: process.cwd(), agentDir: process.cwd(), modelRuntime,
    model: modelRuntime.getModel('sandboxcoder', config.model), thinkingLevel: 'off',
    resourceLoader: loader, noTools: 'builtin', tools: customTools.map(tool => tool.name),
    customTools, sessionManager: SessionManager.inMemory(process.cwd()),
    settingsManager: SettingsManager.inMemory({
      compaction: { enabled: true, reserveTokens: 10000, keepRecentTokens: 16000 },
      retry: { enabled: false }, cacheWarming: 'off',
      enableAnalytics: false, enableInstallTelemetry: false,
    }),
  }));
  session.agent.toolExecution = 'sequential';
  let text = '';
  const flush = async () => {
    if (text) { const delta = text; text = ''; await send({ type: 'event', kind: 'assistant.delta', payload: { text: delta } }); }
  };
  session.subscribe(async event => {
    if (event.type === 'message_update' && event.assistantMessageEvent.type === 'text_delta') {
      text += event.assistantMessageEvent.delta;
      if (text.length >= 256) await flush();
    }
    if (event.type === 'message_end') {
      await flush();
      await send({ type: 'message', message: event.message });
    }
    if (event.type === 'auto_compaction_start' || event.type === 'auto_compaction_end') {
      await send({ type: 'event', kind: 'context.compaction', payload: { phase: event.type } });
    }
  });
  await session.prompt(config.prompt);
  await session.waitForIdle();
  if (failure) throw new Error(failure);
  const last = session.messages.findLast(message => message.role === 'assistant');
  if (!last || last.stopReason !== 'stop') throw fail(last?.stopReason === 'length'
    ? 'model_output_truncated' : 'model_response_failed');
  const reply = session.getLastAssistantText();
  if (!reply?.trim()) throw fail('model_empty_response');
  await send({ type: 'result', result: {
    engine: 'pi-coding-agent', engine_version: '1.5.2', exit_status: 'Submitted',
    submission: reply, reply, api_calls: calls.length, total_tokens: totalTokens, provider_calls: calls,
  } });
}

// Split only LF; Unicode U+2028/U+2029 inside JSON strings are not record delimiters.
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => {
  buffer += chunk;
  if (buffer.length > 2 * 1024 * 1024) { process.exitCode = 1; process.stdin.destroy(); return; }
  let index;
  while ((index = buffer.indexOf('\n')) >= 0) {
    const line = buffer.slice(0, index); buffer = buffer.slice(index + 1);
    let record;
    try { record = JSON.parse(line); } catch { process.exit(1); }
    if (record.type === 'start' && !started) {
      started = true;
      main(record).catch(async error => {
        await send({ type: 'error', error: failure || ('pi_agent_failed: ' + String(error.message).replaceAll(record.api_key, '[redacted]').slice(0, 300)) });
      }).finally(() => { session?.dispose(); process.stdin.destroy(); });
    } else if (record.type === 'operation_output') {
      const request = pending.get(record.id);
      if (!request?.onData || typeof record.text !== 'string') { process.exit(1); }
      request.onData(Buffer.from(record.text));
    } else if (record.type === 'tool_result') {
      const request = pending.get(record.id);
      if (!request) { process.exit(1); }
      pending.delete(record.id); request.resolve(record.result);
    } else { process.exit(1); }
  }
});
process.stdin.on('end', () => {
  // Parent death/cancellation must not leave a paid model request or Node child alive.
  session?.agent.abort();
  process.exit(1);
});
