# Pausing AstraBot-Gen for maintenance

Run the commands from the Gen worker shell so they use its Redis connection, `GEN_QUEUE_NAME` and `REDIS_QUEUE_PREFIX`. All live consumers of this queue must run the version that supports pause. Use the instance count shown by Render, including every consumer that reads this queue.

```sh
python -m gen_queue_control pause
python -m gen_queue_control status
python -m gen_queue_control wait PAUSE_ID --expect-workers 1 --timeout 7200
```

`pause` returns a pause ID. `wait` requires a fresh report from each expected worker that acknowledges that exact ID, has zero active jobs, and has finished any Seedance recovery sweep already in progress. `status` includes the queued count. Use `--require-empty` when the maintenance operation also requires an empty Redis list. Jobs submitted during a pause stay in the list in order, so an empty-list requirement can time out if producers keep submitting. The pause persists through worker restarts and wait timeouts.

After the worker is running and you have verified the new version, resume the same pause from the worker shell.

```sh
python -m gen_queue_control resume PAUSE_ID
```

During a pause the Gen worker claims no new jobs, and other queues can still run. The CLI does not change producers, cancel jobs, or update balances. The pause and worker reports are scoped to this queue. Older workers ignore the pause, so the first rollout of this feature still requires a separate safe maintenance window.

The staging workflow starts disposable Redis on a GitHub Actions runner. It runs the worker with synthetic handlers and checks active-job counts, preservation of queued jobs, waiting for in-progress recovery, and resume after replacing the worker loop. It uses no Telegram or provider tokens.
