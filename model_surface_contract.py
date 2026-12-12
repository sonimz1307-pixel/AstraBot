"""Release contract for newly introduced NABEX image models.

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
}
