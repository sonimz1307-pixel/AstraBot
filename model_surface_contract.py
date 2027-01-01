"""Release contract for newly introduced NABEX AI models.

Every new model must be wired on both the website and Telegram surfaces.
Update this registry in the same change as the provider implementation.
CI checks each declared route, menu, mode, worker and reliable queue.
"""

MODEL_SURFACE_CONTRACTS = {
    "gpt_image_26": {
        "website": {
            "frontend_path": "web_workspace_frontend/app.js",
            "frontend_marker": "gpt_image_26: {",
            "api_path": "app/routers/web_workspace_api.py",
            "api_marker": "/image/gpt-image-26/tariffs",
        },
        "telegram": {
            "menu_marker": "GPT Image 2.6 Flare",
            "mode_marker": "gpt_image_26_t2i",
            "worker_path": "worker_workspace_image.py",
            "worker_marker": "process_telegram_gpt_image_26_job",
            "queue_path": "gpt_image_26_queue.py",
            "queue_marker": "telegram_gpt_image_26_run",
        },
        "billing": {
            "bot_charge_marker": "add_tokens(user_id, -cost_tokens",
            "worker_refund_marker": "refund_seedance25_once",
        },
    },
    "nano_banana_3": {
        "website": {
            "frontend_path": "web_workspace_frontend/app.js",
            "frontend_marker": "nano_banana_3: {",
            "api_path": "app/routers/web_workspace_api.py",
            "api_marker": "/image/nano-banana-3/tariffs",
        },
        "telegram": {
            "menu_marker": "Nano Banana 3",
            "mode_marker": "nano_banana_3_t2i",
            "worker_path": "worker_workspace_image.py",
            "worker_marker": "process_telegram_nano_banana_3_job",
            "queue_path": "nano_banana_3_queue.py",
            "queue_marker": "telegram_nano_banana_3_run",
        },
        "billing": {
            "bot_charge_marker": "charge_nb3_once(billing_supabase, charge)",
            "worker_refund_marker": "refund_nb3_once",
        },
    },
    "seedance25": {
        "website": {
            "frontend_path": "web_workspace_frontend/app.js",
            "frontend_marker": "seedance25: {",
            "api_path": "app/routers/web_workspace_api.py",
            "api_marker": 'if provider == "seedance25" and not SEEDANCE25_WORKSPACE_GENERATION_ENABLED:',
        },
        "telegram": {
            "menu_marker": "seedance25-480p",
            "mode_marker": 'provider_kind = "seedance25"',
            "worker_path": "worker_redactor.py",
            "worker_marker": 'job = await pause.receive_reliable(\n                "redis_seedance25"',
            "queue_path": "queue_redis.py",
            "queue_marker": "async def dequeue_reliable_job(",
        },
        "billing": {
            "bot_charge_marker": "charge_seedance25_once(",
            "charge_path": "main.py",
            "worker_refund_marker": "_seedance25_refund_once(",
            "refund_path": "worker_redactor.py",
        },
    },
    "kling45": {
        "website": {
            "frontend_path": "web_workspace_frontend/app.js",
            "frontend_marker": "kling45: {",
            "api_path": "app/routers/web_workspace_api.py",
            "api_marker": 'if provider == "kling45" and not KLING45_WORKSPACE_GENERATION_ENABLED:',
        },
        "telegram": {
            "menu_marker": "Kling 4.5",
            "mode_marker": "kling45_wait_prompt",
            "worker_path": "app/services/workspace_worker_jobs.py",
            "worker_marker": "process_tg_kling45_video_job",
            "queue_path": "queue_redis.py",
            "queue_marker": "async def enqueue_reliable_job(",
        },
        "billing": {
            "bot_charge_marker": "charge_kling45_once",
            "charge_path": "kling45_telegram_handler.py",
            "worker_refund_marker": "refund_kling45_once",
            "refund_path": "app/services/workspace_worker_jobs.py",
        },
    },
    "happywan": {
        "website": {
            "frontend_path": "web_workspace_frontend/app.js",
            "frontend_marker": "happywan: {",
            "api_path": "app/routers/web_workspace_api.py",
            "api_marker": 'elif provider == "happywan":',
        },
        "telegram": {
            "menu_marker": "HappyWan Text → Video",
            "mode_marker": "happywan_settings",
            "worker_path": "happywan_worker.py",
            "worker_marker": "process_tg_happywan_video_job",
            "queue_path": "happywan_config.py",
            "queue_marker": "HAPPYWAN_QUEUE_NAME =",
        },
        "billing": {
            "bot_charge_marker": "charge_happywan_once",
            "charge_path": "happywan_billing.py",
            "worker_refund_marker": "refund_happywan_once",
            "refund_path": "happywan_worker.py",
        },
    },
}
