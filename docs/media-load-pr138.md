# Offline parallel media measurements for PR #138

Run from the repository root with Python 3.11+, HTTPX and Pillow installed.

```sh
python -B scripts/media_load_probe.py --baseline --waves
```

The baseline option requires local commit a5da7d9. Omit it to test the current checkout alone. The probe reads selected worker branches from source and runs them with synthetic HTTPX streams, stub provider calls and local temporary files. It does not start services. Run on Windows or Linux with /proc. Tests use one asyncio event loop per process, so synchronous Pillow work is serialized. They do not model multiple service processes sharing a host.

## Results

Windows, Python 3.12, HTTPX 0.27.2, Pillow 10.4.0. Application code at 2bbda82. See [all 27 results](media-load-pr138.jsonl) for per-wave values. All sizes below are MiB. Each row in the raw data has its own process. RSS is the OS lifetime working-set high-water mark including imports. For originals and video the initialization peak often dominates.

| Path | Peak RSS at 1 / 3 / 5 jobs | File length at 5 | Allocated at 5 | Open files at 5 |
|---|---:|---:|---:|---:|
| Seedance base | 51.04 / 83.71 / 115.80 | 0 | 0 | 0 |
| Seedance PR | 43.32 / 83.56 / 79.97 | 80 | 80 | 20 |
| SiteImage grid | 64.71 / 64.75 / 65.02 | 90 | 118.56 | 15 |
| AstraBot and webhok2 originals | 38.54 / 38.54 / 38.63 | 60 | 86.59 | 15 |
| Telegram video fallback | 37.41 / 37.34 / 36.96 | 160 | 175.56 | 5 |

Seedance uses three images and one video of 4 MiB each, with buffered HTTPX GETs and mocked uploads. Gallery uses three unique 2048 x 1024 PPM images in four slots, with real Pillow decoding and JPEG grid creation. Originals uses three unique 4 MiB bodies in four slots. Video forces URL rejection and consumes the complete 32 MiB multipart upload. No audio transcoding, database, queue, live network, GPU work or production memory measurements are included.

Disk measurements use open handles at a synchronized point with all files populated, before cleanup. Allocation includes filesystem preallocation and varies between runs. The largest observed allocation was 176 MiB during cancellation of five video jobs. This is a sample, not a deployment capacity limit. Each PR path also ran five concurrent failures and five task cancellations. All tracked handles were closed and the dedicated directory was empty before teardown after every wave.

## Sustained load

At five concurrent jobs the one-wave Seedance peak dropped 31%. With five consecutive waves it was nearly unchanged (183.88 vs 183.80). With 20 waves it fell from 316.39 to 295.65, about 6.6%. At the end of 20 waves the PR still held 204.71 MiB RSS versus 84.67 on the base. HTTPX response objects held 172 MiB of synthetic bodies on the PR and 52 MiB on the base. After diagnostic collection RSS was 32.68 and 32.76 respectively. No forced collection occurred between waves.

These measurements show sensitivity to Python collection timing. They do not establish a permanent leak or predict the Render peak. The next experiment should stream Seedance downloads directly to temporary files before materializing upload bytes, then repeat the same workload. Keep forced collection out of the worker.
