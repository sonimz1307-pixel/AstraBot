/* NABEX_WORKSPACE_MODULE_REGISTRY_V1
 * Small dependency-free loader for future isolated Workspace feature modules.
 * This module is intentionally not wired into app.js until feature adapters
 * have explicit dependency contracts and dedicated browser coverage.
 */

export function createWorkspaceModuleRegistry(loaders) {
  const definitions = loaders && typeof loaders === 'object' ? loaders : {};
  const loaded = new Map();
  const inFlight = new Map();

  function has(name) {
    return loaded.has(name);
  }

  function isLoading(name) {
    return inFlight.has(name);
  }

  function load(name) {
    if (loaded.has(name)) return Promise.resolve(loaded.get(name));
    if (inFlight.has(name)) return inFlight.get(name);

    const loader = definitions[name];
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

  return Object.freeze({ load, has, isLoading });
}
