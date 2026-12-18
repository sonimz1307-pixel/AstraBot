import assert from 'node:assert/strict';
import test from 'node:test';
import { createWorkspaceModuleRegistry } from '../web_workspace_frontend/nabex-workspace-module-registry.mjs';

test('concurrent requests share one in-flight module load', async () => {
  let calls = 0;
  let resolveLoad;
  const registry = createWorkspaceModuleRegistry({
    video: () => {
      calls += 1;
      return new Promise((resolve) => { resolveLoad = resolve; });
    },
  });

  const first = registry.load('video');
  const second = registry.load('video');
  assert.equal(registry.isLoading('video'), true);
  await Promise.resolve();
  assert.equal(calls, 1);

  const namespace = { render: () => 'video' };
  resolveLoad(namespace);
  assert.equal(await first, namespace);
  assert.equal(await second, namespace);
  assert.equal(await registry.load('video'), namespace);
  assert.equal(calls, 1, 'loaded module must be cached');
  assert.equal(registry.has('video'), true);
  assert.equal(registry.isLoading('video'), false);
});

test('failed load clears the in-flight entry and can be retried', async () => {
  let calls = 0;
  const registry = createWorkspaceModuleRegistry({
    image: async () => {
      calls += 1;
      if (calls === 1) throw new Error('temporary chunk failure');
      return { render: () => 'image' };
    },
  });

  await assert.rejects(registry.load('image'), /temporary chunk failure/);
  assert.equal(registry.has('image'), false);
  assert.equal(registry.isLoading('image'), false);
  const namespace = await registry.load('image');
  assert.equal(namespace.render(), 'image');
  assert.equal(calls, 2);
});

test('unknown module names reject without mutating registry state', async () => {
  const registry = createWorkspaceModuleRegistry({});
  await assert.rejects(registry.load('billing'), /Unknown Workspace module/);
  assert.equal(registry.has('billing'), false);
  assert.equal(registry.isLoading('billing'), false);
});

test('invalid module namespace rejects and allows retry', async () => {
  let calls = 0;
  const registry = createWorkspaceModuleRegistry({
    voice: async () => {
      calls += 1;
      return calls === 1 ? null : { mount: () => true };
    },
  });

  await assert.rejects(registry.load('voice'), /returned no module namespace/);
  assert.equal(registry.isLoading('voice'), false);
  assert.equal((await registry.load('voice')).mount(), true);
  assert.equal(calls, 2);
});

test('additional feature modules can be registered after initial creation', async () => {
  const registry = createWorkspaceModuleRegistry({});
  assert.equal(registry.hasLoader('siteCreator'), false);
  registry.register('siteCreator', async () => ({ render: () => 'site' }));
  assert.equal(registry.hasLoader('siteCreator'), true);
  assert.equal((await registry.load('siteCreator')).render(), 'site');
  assert.throws(() => registry.register('siteCreator', async () => ({})), /already registered/);
});
