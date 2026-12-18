# NABEX Workspace on-demand module extraction

Status: dependency audit / design checkpoint only. No runtime code, payment code,
authentication code, generation adapter, database schema, or production setting
is changed by this checkpoint.

## Baseline inspected

- Base branch: `main`
- Base commit at branch creation: `ab632fe30648b0f3e32261b4f369ad562adbe61e`
- `web_workspace_frontend/app.js`: 626,959 bytes, 13,493 lines at audit time.
- The entry file is a classic script with shared top-level lexical state and
  function declarations. It is not a set of independently importable modules.
- The only dynamic import found in `app.js` is the already-existing
  `nabex-showcase-media.js` import.
- `nabex-workspace-loader.js` already defers the runtime on the desktop
  showcase, but intentionally loads the complete runtime on mobile and direct
  Workspace entry. It does not reduce mobile Workspace startup.
- `activateStudio(studio, options)` is the existing central navigation
  boundary. It updates shared state, triggers per-studio data loading, then
  calls the common renderer and persistence layer.
- `renderWorkspace()` and `renderInspector()` dispatch to studio-specific
  render functions. These functions currently share globals/state and cannot
  safely be moved into ES modules without an explicit dependency contract.

## Safe extraction strategy

Do not split the monolith by moving arbitrary function blocks. ES modules have
their own scope; the current runtime relies on shared lexical bindings. A naive
move would break function visibility, state updates, event handlers, or
restoration of pending generation tasks.

Use an incremental factory/registry design:

1. Introduce a tiny, side-effect-free module registry with a single in-flight
   promise per module key, retry after failed import, and no duplicate imports.
2. Keep the existing app shell, shared state, API client, auth, billing,
   token accounting, task recovery, and event delegation in the eager runtime.
3. Extract one cohesive studio feature at a time behind an adapter factory.
   Pass an explicit context object; do not rely on implicit globals.
4. Trigger module loading from the existing `activateStudio` boundary before
   studio rendering. Preserve the current synchronous fallback renderer until
   the module is ready, then render the selected studio.
5. Preload only the next likely module after idle, and never preload hidden
   video/media assets as part of this work.

## Initial candidate boundaries

- First extraction candidate: a UI-only studio renderer/inspector pair with
  minimal dependencies, after a symbol/reference audit proves the boundary.
- Keep chat eager in the first phase to protect first interaction and the
  existing chat startup target.
- Keep `nabex-payments.js`, auth flows, balance/token state, API transport,
  task queues, polling, refunds, and recovery in the eager core.
- Treat Video, Image, Voice, Music, Prompt Library, Site Creator, History,
  Profile, and Partner as separate candidates only after each module's
  dependency list and side effects are documented.

No candidate is approved for extraction solely by its size. Prefer a module
whose UI and event contract can be isolated without moving billing, generation,
or cross-studio state.

## Required invariants

- Chat opens without waiting for any studio module.
- Switching studios loads at most one copy of a module; concurrent requests
  share the same promise.
- Failed module loads clear the in-flight entry and can be retried.
- Returning to a studio preserves existing state and scroll/focus behaviour.
- Existing history caching and request coalescing remain intact.
- No new API requests occur solely because a module was imported.
- No generation is started by import, preloading, or module initialization.
- Payments, auth, token debits/refunds, and generation recovery remain in the
  existing eager runtime and are not rewritten in this phase.
- Desktop showcase deferred loading and its existing fallback behaviour remain
  unchanged.

## CI / browser acceptance gates for implementation PRs

Run against the exact candidate commit:

- Existing full CI and current workspace regression suites.
- Mobile 320px and 390px, desktop 1440px.
- First chat paint/readiness and first interaction.
- Direct mobile Workspace boot and deep links (auth, top-up, model previews).
- Rapid studio switching, concurrent module request coalescing, failed import
  and retry, reload with pending tasks, and return-to-studio state restoration.
- Request accounting: no extra API requests on switching; no hidden video
  requests; no eager loading of unused studio chunks.
- Compare initial JS transfer bytes and parse/evaluation timing against the
  same `main` baseline. Report cold-cache and warm-cache results separately.

## Stop conditions

Stop and redesign the boundary if a proposed module needs to import the app
entry, accesses mutable globals directly, changes payment/auth/generation
contracts, duplicates a listener, or requires a database/production change.
Do not merge or deploy this checkpoint.
