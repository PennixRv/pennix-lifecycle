import { execFile } from 'node:child_process';
import { lstatSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { isDeepStrictEqual, promisify } from 'node:util';

const run = promisify(execFile);

export function assertPluginSdk(client) {
  const required = ['getDaemonConfig', 'listPlugins', 'invokePluginRpc', 'installPluginSource',
    'previewPluginUpdates', 'applyPluginUpdates', 'removePlugin', 'enablePlugin', 'disablePlugin'];
  if (required.some(name => typeof client[name] !== 'function')) throw new Error('plugin SDK unavailable');
}

function storedSettings(home, id, name) {
  const path = join(home, 'plugin-settings', id, `${name}.json`);
  try {
    const info = lstatSync(path);
    if (!info.isFile() || info.uid !== process.getuid() || info.size > 256 * 1024
        || realpathSync(path) !== path) throw new Error('unsafe settings path');
    const raw = readFileSync(path, 'utf8');
    const stored = JSON.parse(raw);
    // v0.17.1 can persist migrations during a normal settings read.
    if (stored.version !== 1 || !stored.values || Array.isArray(stored.values)
        || typeof stored.values !== 'object') throw new Error('unreviewed settings schema');
    return { values: stored.values, revision: createHash('sha256').update(raw).digest('hex') };
  } catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
}

async function writeDisabledSettings(client, home, id, name, previous, values) {
  if (typeof client.getPluginCatalog !== 'function'
      || (await client.getPluginCatalog()).some(plugin => plugin.id === id)) {
    throw new Error('disabled plugin runtime not verified; settings unchanged');
  }
  // A disabled native settings store has no subprocess writer; retain its version-1 envelope and revision.
  for (const path of [home, join(home, 'plugin-settings'), join(home, 'plugin-settings', id)]) {
    try { mkdirSync(path, { mode: 0o700 }); } catch (error) { if (error.code !== 'EEXIST') throw error; }
    const info = lstatSync(path);
    if (!info.isDirectory() || info.uid !== process.getuid() || realpathSync(path) !== path) {
      throw new Error('unsafe settings directory');
    }
  }
  const target = join(home, 'plugin-settings', id, `${name}.json`);
  const temporary = `${target}.${randomUUID()}.tmp`;
  try {
    writeFileSync(temporary, JSON.stringify({ version: 1, values }), { flag: 'wx', mode: 0o600 });
    const current = storedSettings(home, id, name);
    if ((current?.revision ?? 'missing') !== previous.revision) throw new Error('settings changed after planning');
    renameSync(temporary, target);
  } finally { rmSync(temporary, { force: true }); }
}

function stableVersionAtLeast(version, minimum) {
  if (typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) return false;
  const actual = version.split('.').map(Number);
  const expected = minimum.split('.').map(Number);
  const firstDifference = actual.findIndex((part, index) => part !== expected[index]);
  return firstDifference === -1 || actual[firstDifference] > expected[firstDifference];
}

export async function managePlugins(client, home, daemonStatus) {
  assertPluginSdk(client);
  const request = JSON.parse(readFileSync(0, 'utf8'));
  const { id, url, blocks, settingsContract, settingsContractsByRef, settingsUpgrade, composerReleases, server } = request;
  if (!/^[a-z0-9-]+$/.test(id) || !blocks.every(name => /^[a-z]+$/.test(name))
      || (server !== undefined && server !== daemonStatus.serverId)) throw new Error('invalid target');
  if ((await client.getDaemonConfig()).config.pluginsEnabled !== true) {
    throw new Error('plugins disabled for daemon');
  }
  const targetRelease = composerReleases?.[request.requireVersion ?? request.ref];
  if (targetRelease && !stableVersionAtLeast(daemonStatus.daemonVersion, targetRelease.minDaemon)) {
    return { requiresDaemonVersion: targetRelease.minDaemon, daemonVersion: daemonStatus.daemonVersion ?? null };
  }

  const snapshot = async () => {
    const item = (await client.listPlugins()).find(plugin => plugin.id === id);
    const recovering = ['inspect-recovery', 'prove-retained'].includes(request.action);
    if (recovering && typeof client.getPluginCatalog !== 'function') {
      throw new Error('plugin runtime catalog unavailable; preserve unknown');
    }
    if (typeof client.getPluginCatalog === 'function') {
      const active = (await client.getPluginCatalog()).some(plugin => plugin.id === id);
      if (active && (!item || item.enabled === false)) {
        throw new Error('disabled or removed plugin runtime not verified; preserve unknown');
      }
      if (recovering && active !== (item?.status === 'running')) {
        throw new Error('plugin runtime and installation disagree; preserve unknown');
      }
    }
    if (!item) {
      const residue = blocks.some(name => storedSettings(home, id, name) !== null);
      return { server: daemonStatus.serverId, plugin: null, residue };
    }
    const installation = item.installation;
    const identity = installation?.identity;
    if (identity?.kind !== 'git' || identity.remote !== url || identity.pluginPath !== '.'
        || !/^[0-9a-f]{40}$/.test(installation.currentRevision)
        || !item.path.startsWith(`${home}/plugins/${id}/`) || realpathSync(item.path) !== item.path) {
      throw new Error('unknown plugin installation');
    }
    const git = args => run('git', ['--no-optional-locks', '-C', item.path, ...args], { timeout: 10000 });
    if ((await git(['rev-parse', 'HEAD'])).stdout.trim() !== installation.currentRevision
        || (await git(['status', '--porcelain', '--untracked-files=normal'])).stdout) {
      throw new Error('plugin checkout drift');
    }
    const upgraded = settingsUpgrade?.ref === installation.currentRevision
      || settingsUpgrade?.refs?.includes(installation.currentRevision);
    const contract = composerReleases?.[installation.currentRevision]?.contract
      ?? (upgraded ? settingsUpgrade.contract : (settingsContractsByRef?.[installation.currentRevision] ?? settingsContract));
    const contractPaths = Object.keys(contract);
    const blobs = (await git(['rev-parse', ...contractPaths.map(path => `HEAD:${path}`)])).stdout.trim().split('\n');
    if (contractPaths.some((path, index) => blobs[index] !== contract[path])) {
      throw new Error('plugin settings contract changed');
    }
    const settings = {};
    for (const name of blocks) {
      const values = storedSettings(home, id, name);
      if (item.status === 'running' && !recovering) {
        const result = await client.invokePluginRpc(id, `settings.${name}.read`, {});
        if (result.status !== 'ready') throw new Error('unavailable settings');
        settings[name] = { values: result.values, revision: result.revision };
      } else {
        settings[name] = { values: values?.values ?? null, revision: values?.revision ?? 'missing' };
      }
    }
    return { server: daemonStatus.serverId, plugin: { path: item.path, enabled: item.enabled,
      status: item.status, ref: installation.currentRevision, registry: identity.registry ?? null, settings } };
  };

  if (request.action === 'prove-retained') {
    // These reviewed releases serialize source status behind plugin updates.
    if (!['0.21.1', '0.23.2'].includes(daemonStatus.daemonVersion)
        || typeof client.getPluginSourceStatus !== 'function') {
      throw new Error('native plugin queue barrier unavailable');
    }
    const states = await client.getPluginSourceStatus(id);
    const state = await snapshot();
    const [source] = states;
    const plugin = state.plugin;
    if (states.length !== 1 || source?.id !== id || source.path !== plugin?.path
        || source.installation?.currentRevision !== plugin.ref || plugin.status !== 'running') {
      throw new Error('native source and runtime do not agree');
    }
    const root = join(home, 'plugins', id);
    const generation = plugin.path.slice(root.length + 1).split('/');
    if (generation.length !== 2 || generation[1] !== 'checkout'
        || !/^[0-9a-f-]{36}$/.test(generation[0])
        || !isDeepStrictEqual(readdirSync(root), [generation[0]])) {
      throw new Error('an unaccounted plugin generation remains');
    }
    const staging = join(home, 'plugins', '.staging');
    try {
      if (realpathSync(staging) !== staging || readdirSync(staging).length) throw new Error('plugin staging is not empty');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
    return state;
  }
  const before = await snapshot();
  if (request.action === 'inspect' || request.action === 'inspect-recovery') return before;
  if (!isDeepStrictEqual(before, request.before)) throw new Error('state changed after planning');
  const { plugin } = before;
  let warning;
  switch (request.action) {
    case 'install':
      if (plugin || before.residue || !/^[0-9a-f]{40}$/.test(request.ref)) throw new Error('invalid install');
      await client.installPluginSource({ id, source: url, ref: request.ref });
      break;
    case 'update': {
      if (!plugin || plugin.registry || !/^[0-9a-f]{40}$/.test(request.ref)) throw new Error('invalid update');
      const [item] = await client.previewPluginUpdates({ pluginId: id, target: { kind: 'git', ref: request.ref } });
      const proposal = item?.proposal;
      if (item?.id !== id || item.outcome !== 'update' || proposal?.target?.commit !== request.ref
          || proposal.expected.revision !== plugin.ref || proposal.expected.identity.remote !== url
          || proposal.expected.identity.registry) throw new Error('unexpected update proposal');
      const [result] = await client.applyPluginUpdates([proposal]);
      if (result?.id !== id || result.outcome !== 'updated') throw new Error('native update failed');
      warning = result.warning;
      if (warning !== undefined && (typeof warning !== 'string' || !warning.trim())) throw new Error('invalid native update warning');
      break;
    }
    case 'remove':
      if (!plugin) throw new Error('plugin missing');
      if (request.preserveKnownSettings) {
        const path = join(home, 'plugin-settings', id);
        try {
          const info = lstatSync(path);
          if (!info.isDirectory() || info.uid !== process.getuid() || realpathSync(path) !== path
              || readdirSync(path).some(name => !blocks.includes(name.replace(/\.json$/, ''))
                || !name.endsWith('.json'))) {
            throw new Error('unreviewed settings would be removed; preserve installation');
          }
        } catch (error) {
          if (error.code !== 'ENOENT') throw error;
        }
      }
      await client.removePlugin(id);
      break;
    case 'enable':
      await client.enablePlugin(id);
      break;
    case 'disable':
      await client.disablePlugin(id);
      break;
    case 'settings': {
      const name = request.block;
      if (!blocks.includes(name) || !plugin?.settings[name]?.revision) throw new Error('settings unavailable');
      if (plugin.enabled === false && plugin.status === 'disabled') {
        await writeDisabledSettings(client, home, id, name, plugin.settings[name], request.values);
        break;
      }
      const result = await client.invokePluginRpc(id, `settings.${name}.write`,
        { revision: plugin.settings[name].revision, values: request.values });
      if (result.status !== 'saved' || !isDeepStrictEqual(result.values, request.values)) {
        throw new Error('settings write did not converge');
      }
      break;
    }
    default:
      throw new Error('unknown action');
  }
  return { ...await snapshot(), ...(warning ? { warning } : {}) };
}
