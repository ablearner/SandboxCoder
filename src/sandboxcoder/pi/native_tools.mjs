// Native Pi tool semantics; every filesystem operation is delegated to Docker.
import path from 'node:path';
import { minimatch } from 'minimatch';
import {
  createReadToolDefinition, createWriteToolDefinition, createEditToolDefinition,
  createBashToolDefinition, createLsToolDefinition, createFindToolDefinition,
  createGrepToolDefinition, truncateHead,
} from '@earendil-works/pi-coding-agent';

export function nativeTools(mode, proxy, emit, checkBudget) {
  if (!['plan', 'code'].includes(mode)) throw new Error('invalid_agent_mode');
  const cwd = '/workspace';
  function checkedPath(value = '.') {
    if (typeof value !== 'string' || /[\x00-\x1f\x7f\\]/.test(value)
        || value.startsWith('~') || value.split('/').includes('..')) throw new Error('Invalid workspace path');
    const resolved = path.posix.resolve(cwd, value);
    if (resolved !== cwd && !resolved.startsWith(cwd + '/')) throw new Error('Path outside workspace');
    return resolved;
  }
  // A fresh set per invocation binds cancellation and avoids mutable global tool context.
  function definitions(signal) {
    const call = async (op, args = {}, onData) => {
      checkBudget();
      const result = await proxy(op, args, signal, onData);
      if (result.error) throw new Error(result.error);
      return result.value;
    };
    const files = {
      access: p => call('access', { path: p }),
      readFile: async p => Buffer.from((await call('read', { path: p })).data, 'base64'),
      writeFile: (p, content) => call('write', { path: p, content }),
      mkdir: p => call('mkdir', { path: p }),
    };
    const read = createReadToolDefinition(cwd, { operations: files });
    read.description += ' This workbench only supports bounded UTF-8 project files; image/binary delivery is unavailable.';
    const ls = createLsToolDefinition(cwd, { operations: {
      exists: p => call('exists', { path: p }),
      stat: async p => { const info = await call('stat', { path: p }); return { isDirectory: () => info.directory }; },
      readdir: p => call('readdir', { path: p }),
    } });
    const find = createFindToolDefinition(cwd, { operations: {
      exists: p => call('exists', { path: p }),
      glob: async (pattern, p, options) => {
        const result = await call('glob', { path: p, pattern, limit: 4096 });
        if (result.truncated) throw new Error('Find result exceeded transport limit; narrow the path or pattern');
        let effective = pattern;
        if (effective.includes('/') && !effective.startsWith('/') && !effective.startsWith('**/')) effective = '**/' + effective;
        effective = effective.replace(/\/\*\*$/, '/**/*');
        return result.lines.map(name => name.replace(/^\.\//, '')).filter(name => minimatch(
          effective.startsWith('/') ? path.posix.join(p, name) : name, effective,
          { dot: true, matchBase: true, noext: true, nonegate: true, nocase: effective === effective.toLowerCase() },
        )).slice(0, options.limit);
      },
    } });
    // GrepOperations cannot replace local rg. Preserve the SDK schema/prompt but override execute.
    const grep = createGrepToolDefinition(cwd);
    grep.execute = async (_id, args) => {
      const result = await call('grep', { ...args, path: checkedPath(args.path) });
      const truncated = truncateHead(result.lines.join('\n'));
      return { content: [{ type: 'text', text: (truncated.content || (result.truncated ? 'Search output exceeded display limits' : 'No matches found'))
        + (result.truncated || truncated.truncated ? '\n[Results truncated; narrow the search]' : '') }],
      details: { truncation: truncated, matchLimitReached: result.truncated ? (args.limit ?? 100) : undefined } };
    };
    const tools = [read, ls, find, grep];
    if (mode === 'code') tools.push(
      createWriteToolDefinition(cwd, { operations: files }),
      createEditToolDefinition(cwd, { operations: files }),
      createBashToolDefinition(cwd, { exposeSessionEnvironment: false, operations: {
        exec: async (command, dir, options) => {
          checkBudget();
          const result = await proxy('bash', { command, cwd: dir, timeout: options.timeout }, signal, options.onData);
          if (result.error) throw new Error(result.error);
          if (result.truncated) options.onData(Buffer.from('\n[Output truncated by workbench transport limit; rerun a narrower command]\n'));
          return { exitCode: result.returncode };
        },
      } }),
    );
    return tools;
  }
  return definitions(undefined).map(definition => ({
    ...definition,
    async execute(id, args, signal, onUpdate) {
      checkBudget();
      const input = Object.fromEntries(Object.entries(args).filter(([k]) => !['content', 'edits', 'oldText', 'newText'].includes(k)));
      await emit('tool.started', { tool: definition.name, input });
      try {
        // Normalize paths before SDK code can inspect them. Never pass host paths or ctx.cwd.
        const safe = { ...args };
        if (definition.name !== 'bash') safe.path = checkedPath(args.path);
        const tool = definitions(signal).find(t => t.name === definition.name);
        const result = await tool.execute(id, safe, signal, onUpdate);
        if (definition.name === 'bash' && result.details?.fullOutputPath) {
          // SDK spool files belong to the trusted control process, not the workspace.
          // Do not advertise them as readable project files.
          const spool = result.details.fullOutputPath;
          for (const block of result.content) if (block.type === 'text') {
            block.text = block.text.replaceAll(spool, '(unavailable; rerun a narrower command)');
          }
          delete result.details.fullOutputPath;
          if (result.structuredContent) delete result.structuredContent.full_output_path;
        }
        await emit('tool.finished', { tool: definition.name, output: result.content.filter(c => c.type === 'text').map(c => c.text).join('\n'), details: result.details ?? {} });
        return result;
      } catch (error) {
        await emit('tool.finished', { tool: definition.name, error: String(error.message) });
        throw error;
      }
    },
  }));
}
