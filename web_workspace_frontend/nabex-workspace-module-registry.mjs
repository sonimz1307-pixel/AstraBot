/* NABEX_WORKSPACE_MODULE_REGISTRY_V1
 * Small dependency-free loader for isolated Workspace feature modules.
 * Successful imports are cached; concurrent imports share one promise.
 * Failed imports clear the in-flight entry and can be retried.
 */
export function createWorkspaceModuleRegistry(initialLoaders) {
  const definitions = new Map(Object.entries(initialLoaders || {}));
  const loaded = new Map();
  const inFlight = new Map();

  function register(name, loader) {
    if (typeof name !== 'string' || !name.trim() || typeof loader !== 'function') {
      throw new TypeError('Workspace module registration requires a name and loader');
    }
    if (definitions.has(name)) throw new Error('Workspace module already registered: ' + name);
    definitions.set(name, loader);
    return api;
  }

  function hasLoader(name) {
    return definitions.has(name);
  }

  function has(name) {
    return loaded.has(name);
  }

  function isLoading(name) {
    return inFlight.has(name);
  }

  function load(name) {
    if (loaded.has(name)) return Promise.resolve(loaded.get(name));
    if (inFlight.has(name)) return inFlight.get(name);

    const loader = definitions.get(name);
    if (typeof loader !== 'function') {
      return Promise.reject(new Error('Unknown Workspace module: ' + String(name)));
    }

    const pending = Promise.resolve()
      .then(() => loader())
      .then((moduleNamespace) => {
        if (!moduleNamespace || (typeof moduleNamespace !== 'object' && typeof moduleNamespace !== 'function')) {
          throw new TypeError('Workspace module "' + name + '" returned no module namespace');
        }
        loaded.set(name, moduleNamespace);
        return moduleNamespace;
      })
      .finally(() => {
        inFlight.delete(name);
      });

    inFlight.set(name, pending);
    return pending;
  }

  const api = Object.freeze({ register, hasLoader, load, has, isLoading });
  return api;
}
