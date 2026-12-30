from pathlib import Path
import re
import unittest

from model_surface_contract import MODEL_SURFACE_CONTRACTS


ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


class ModelSurfaceParityTests(unittest.TestCase):
    def test_every_new_model_declares_both_customer_surfaces(self):
        self.assertTrue(MODEL_SURFACE_CONTRACTS)
        for model, contract in MODEL_SURFACE_CONTRACTS.items():
            with self.subTest(model=model):
                self.assertIn("website", contract)
                self.assertIn("telegram", contract)
                self.assertIn("billing", contract)
                for key in ("frontend_path", "frontend_marker", "api_path", "api_marker"):
                    self.assertTrue(contract["website"].get(key), f"{model}: missing website {key}")
                for key in ("menu_marker", "mode_marker", "worker_path", "worker_marker", "queue_path", "queue_marker"):
                    self.assertTrue(contract["telegram"].get(key), f"{model}: missing Telegram {key}")

    def test_website_frontend_and_backend_are_registered(self):
        for model, contract in MODEL_SURFACE_CONTRACTS.items():
            website = contract["website"]
            with self.subTest(model=model):
                self.assertIn(website["frontend_marker"], _read(website["frontend_path"]))
                self.assertIn(website["api_marker"], _read(website["api_path"]))

    def test_telegram_menu_modes_worker_and_reliable_queue_exist(self):
        main = _read("main.py")
        for model, contract in MODEL_SURFACE_CONTRACTS.items():
            tg = contract["telegram"]
            with self.subTest(model=model):
                self.assertIn(tg["menu_marker"], main)
                self.assertIn(tg["mode_marker"], main)
                self.assertIn(tg["worker_marker"], _read(tg["worker_path"]))
                self.assertIn(tg["queue_marker"], _read(tg["queue_path"]))

    def test_seedance25_telegram_image_to_video_uses_reference_submission(self):
        worker = _read("worker_redactor.py")
        self.assertIn('mode in {"image_to_video", "omni_reference"}', worker)
        self.assertIn('elif not image_urls:', worker)
        self.assertIn("run_seedance25_omni_reference_urls(", worker)
        self.assertIn('mode == "text_to_video"', worker)

    def test_billing_and_failure_settlement_are_present(self):
        for model, contract in MODEL_SURFACE_CONTRACTS.items():
            billing = contract["billing"]
            charge_source = _read(billing.get("charge_path", "main.py"))
            refund_source = _read(billing.get("refund_path", "worker_workspace_image.py"))
            with self.subTest(model=model):
                self.assertIn(billing["bot_charge_marker"], charge_source)
                self.assertIn(billing["worker_refund_marker"], refund_source)

    def test_new_model_launches_are_gated(self):
        main = _read("main.py")
        worker = _read("worker_workspace_image.py")
        self.assertIn("NABEX_GPT_IMAGE_26_TELEGRAM_ENABLED", main)
        self.assertIn("NABEX_GPT_IMAGE_26_TELEGRAM_ENABLED", worker)
        self.assertIn("nb3_telegram_generation_enabled()", main)
        self.assertIn("nb3_worker_enabled()", worker)

        happywan = _read("happywan_kie.py")
        frontend = _read("web_workspace_frontend/app.js")
        workspace_api = _read("app/routers/web_workspace_api.py")
        self.assertIn("HAPPYWAN_TARIFF_APPROVED = True", happywan)
        self.assertIn('HAPPYWAN_GENERATION_ENABLED = os.getenv("HAPPYWAN_GENERATION_ENABLED", "false")', happywan)
        self.assertIn("if not HAPPYWAN_GENERATION_ENABLED and not task_id:", happywan)
        self.assertIn("if not HAPPYWAN_GENERATION_ENABLED:", main)
        self.assertIn("if not HAPPYWAN_GENERATION_ENABLED:", workspace_api)
        for workspace_frontend in (frontend, _read("production/timeweb/site/app.js")):
            self.assertIn(
                "state.me?.happywan_workspace_text_to_video_enabled === true && state.video.mode === 'text_to_video'",
                workspace_frontend,
            )
            self.assertIn("state.video.provider === 'happywan' && !happyWanTextToVideoAllowed()", workspace_frontend)


    def test_happywan_worker_is_started_by_existing_media_worker(self):
        media_worker = _read("worker_workspace_media.py")
        happywan_worker = _read("happywan_worker.py")
        config = _read("happywan_config.py")
        self.assertIn("def happywan_worker_startup_allowed(env=None)", config)
        self.assertIn("from happywan_config import happywan_worker_startup_allowed", media_worker)
        self.assertIn("if happywan_worker_startup_allowed():", media_worker)
        self.assertIn("from happywan_worker import run_happywan_worker", media_worker)
        self.assertIn(
            "consumers.append(asyncio.create_task(run_happywan_worker()))",
            media_worker,
        )
        self.assertLess(
            media_worker.index("if happywan_worker_startup_allowed():"),
            media_worker.index("from happywan_worker import run_happywan_worker"),
        )
        self.assertIn(
            "assert_happywan_queue_isolated(HAPPYWAN_QUEUE_NAME)",
            happywan_worker,
        )

    def test_happywan_staging_entrypoint_isolated_and_fail_closed(self):
        entrypoint = _read("happywan_staging_worker.py")
        validation_call = "    validate_staging_environment()"
        provider_guard = "    if HAPPYWAN_GENERATION_ENABLED:"
        worker_import = "    from happywan_worker import run_happywan_worker"
        self.assertIn("HAPPYWAN_STAGING_SUPABASE_HOST", entrypoint)
        self.assertIn("HAPPYWAN_STAGING_CONFIRMATION", entrypoint)
        self.assertIn("loopback REDIS_URL", entrypoint)
        self.assertIn(validation_call, entrypoint)
        self.assertIn(provider_guard, entrypoint)
        self.assertIn(worker_import, entrypoint)
        self.assertIn("run_happywan_worker(enable_recovery=False)", entrypoint)
        self.assertLess(entrypoint.index(validation_call), entrypoint.index(provider_guard))
        self.assertLess(entrypoint.index(provider_guard), entrypoint.index(worker_import))
        self.assertNotIn("worker_workspace_media.main", entrypoint)


    def test_kling45_workspace_preview_is_visible_but_server_locked(self):
        frontend = _read("web_workspace_frontend/app.js")
        api = _read("app/routers/web_workspace_api.py")
        pricing = _read("kling45_pricing.py")
        self.assertIn("kling45: {", frontend)
        self.assertIn("name: 'Kling 4.5 · Preview'", frontend)
        self.assertIn("state.video.provider === 'kling45'", frontend)
        self.assertIn("state.me?.kling45_pilot_enabled !== true", frontend)
        self.assertIn('os.getenv("KLING45_WORKSPACE_GENERATION_ENABLED", "0") == "1"', api)
        self.assertIn('if provider == "kling45" and not KLING45_WORKSPACE_GENERATION_ENABLED:', api)
        video_run = api.split('@router.post("/video/run")', 1)[1]
        self.assertLess(
            video_run.index('if provider == "kling45" and not KLING45_WORKSPACE_GENERATION_ENABLED:'),
            video_run.index("seedance_price_limit = _workspace_seedance_price_limit"),
        )
        self.assertIn('"480p": 1', pricing)
        self.assertIn('"1080p": 4', pricing)
        self.assertIn("KLING45_ALLOWED_DURATIONS = range(3, 46)", pricing)
        self.assertIn("durationKling45", frontend)
        self.assertIn("resolutionKling45", frontend)
        self.assertIn("Tokens were not charged.", api)

    def test_seedance25_workspace_tariff_is_approved_and_generation_is_opt_in(self):
        frontend = _read("web_workspace_frontend/app.js")
        workspace_api = _read("app/routers/web_workspace_api.py")
        adapter = _read("seedance_25_kie.py")
        self.assertIn("const SEEDANCE25_WORKSPACE_TARIFF_APPROVED = true;", frontend)
        self.assertIn("SEEDANCE25_WORKSPACE_TARIFF_APPROVED = True", workspace_api)
        self.assertIn("if (!SEEDANCE25_WORKSPACE_TARIFF_APPROVED)", frontend)
        self.assertIn("const rate = model === 'seedance25-480p' ? 2 : 4.5;", frontend)
        self.assertIn("const omniRate = model === 'seedance25-480p' ? 1.25 : 2.75;", frontend)
        self.assertIn("Math.ceil(Math.max(4, Math.min(30, duration || 5)) * rate) + 1", frontend)
        self.assertIn('"seedance25-480p": 1.25', adapter)
        self.assertIn('"seedance25-720p": 2.75', adapter)
        self.assertIn("максимум до", frontend)
        self.assertIn("при входном видео до 30 сек", frontend)
        self.assertIn("Math.ceil((30 + outputSeconds) * omniRate) + 1", frontend)
        self.assertIn("const outputSeconds = duration === -1 ? 30 :", frontend)
        self.assertIn("form.append('max_tokens', String(authorizedCost.tokens))", frontend)
        self.assertIn("if (['seedance', 'seedance_kie', 'seedance25', 'happywan'].includes(state.video.provider))", frontend)
        self.assertIn('_workspace_seedance_price_limit(provider, form.get("max_tokens"))', workspace_api)
        self.assertIn('if seedance_price_limit is not None and cost_tokens > seedance_price_limit', workspace_api)
        self.assertIn("SEEDANCE25_WORKSPACE_GENERATION_ENABLED = _seedance25_workspace_generation_enabled()", workspace_api)
        self.assertIn('os.getenv("SEEDANCE25_WORKSPACE_GENERATION_ENABLED", "0").strip() == "1"', workspace_api)
        video_run = workspace_api.split('@router.post("/video/run")', 1)[1]
        self.assertLess(
            video_run.index('if provider == "seedance25" and not SEEDANCE25_WORKSPACE_GENERATION_ENABLED:'),
            video_run.index("seedance_price_limit = _workspace_seedance_price_limit"),
        )
        self.assertIn(
            'if provider == "seedance25" and not SEEDANCE25_WORKSPACE_GENERATION_ENABLED:',
            workspace_api,
        )


    def test_seedance20_frontend_retail_grid_matches_backend(self):
        frontend = _read("web_workspace_frontend/app.js")
        backend = _read("seedance_kie.py")
        frontend_match = re.search(
            r"const basePriceMap = isFast\s*\?\s*\{([^}]+)\}\s*:\s*\{([^}]+)\}",
            frontend,
        )
        self.assertIsNotNone(frontend_match, "Seedance 2.0 frontend price maps must remain explicit.")
        backend_maps = {}
        for model in ("seedance-kie-480p", "seedance-kie-720p"):
            match = re.search(rf'"{model}":\s*\{{([^}}]+)\}}', backend)
            self.assertIsNotNone(match, f"Missing backend retail map for {model}.")
            backend_maps[model] = {
                int(seconds): int(tokens)
                for seconds, tokens in re.findall(r"(\d+)\s*:\s*(\d+)", match.group(1))
            }
        frontend_fast = {
            int(seconds): int(tokens)
            for seconds, tokens in re.findall(r"(\d+)\s*:\s*(\d+)", frontend_match.group(1))
        }
        frontend_720 = {
            int(seconds): int(tokens)
            for seconds, tokens in re.findall(r"(\d+)\s*:\s*(\d+)", frontend_match.group(2))
        }
        self.assertEqual(
            frontend_fast,
            {seconds: tokens + 1 for seconds, tokens in backend_maps["seedance-kie-480p"].items()},
        )
        self.assertEqual(
            frontend_720,
            {seconds: tokens + 1 for seconds, tokens in backend_maps["seedance-kie-720p"].items()},
        )

    def test_seedance20_workspace_price_authorization_matches_backend(self):
        frontend = _read("web_workspace_frontend/app.js")
        kie = _read("seedance_kie.py")
        workspace_api = _read("app/routers/web_workspace_api.py")
        self.assertIn("стоимость рассчитывается по фактической суммарной длительности входного и выходного видео", frontend)
        self.assertNotIn("к запуску прибавляется +${surcharge} ток.", frontend)
        self.assertIn("const basePriceMap = isFast", frontend)
        self.assertIn("const maxProviderTokens = Math.ceil((outputSeconds + 16) * providerUsdPerSecond * 100 / 8)", frontend)
        self.assertIn("Math.max(baseWithoutRetailExtra, maxProviderTokens) + 1", frontend)
        self.assertIn('SEEDANCE_KIE_USD_RUB = float(os.getenv("SEEDANCE_KIE_USD_RUB", "100")', kie)
        self.assertIn('SEEDANCE_KIE_TOKEN_RUB = float(os.getenv("SEEDANCE_KIE_TOKEN_RUB", "8")', kie)
        self.assertIn("SEEDANCE_VIDEO_TOTAL_MAX_DURATION_SEC = 15.4", workspace_api)
        self.assertIn("if reference_video_total_duration_sec > SEEDANCE_VIDEO_TOTAL_MAX_DURATION_SEC", workspace_api)
        self.assertIn("seedance_kie_pricing_breakdown(normalized_model, normalized_duration, input_video_duration_sec=input_video_sec)", workspace_api)

    def test_seedance25_workspace_enqueue_and_refund_fail_closed(self):
        workspace_api = _read("app/routers/web_workspace_api.py")
        billing = _read("seedance25_billing.py")
        self.assertIn("seedance25_enqueue_started = True", workspace_api)
        self.assertIn("seedance25_enqueue_confirmed = True", workspace_api)
        self.assertIn("enqueue_state = await reliable_job_was_enqueued(", workspace_api)
        self.assertIn("if enqueue_state is not False:", workspace_api)
        self.assertIn("async def _workspace_seedance25_refund_confirmed(", workspace_api)
        self.assertIn("def _get_refund_ledger_row(", billing)
        self.assertIn("refund_user_id != uid", billing)
        self.assertIn("if refund_delta != amount:", billing)
        self.assertNotIn("ledger_ref_exists, reason=str(reason)", workspace_api)
        self.assertIn('"error_code": "refund_pending"', workspace_api)
        self.assertIn("Seedance 2.5: возврат токенов не подтверждён.", workspace_api)


    def test_workspace_video_client_request_id_is_sent_and_rotated_after_acceptance(self):
        run_video = _read("web_workspace_frontend/app.js").split("async function runVideo()", 1)[1].split("async function runImage()", 1)[0]
        accepted = "state.video.providerTaskId = data.task_id || data.generation_id || '';"
        generation_guard = "if (!state.video.generationId)"
        request_key = "if (['happywan', 'seedance25', 'kling45'].includes(state.video.provider)) {"
        rotate = "if (['happywan', 'seedance25', 'kling45'].includes(state.video.provider)) state.video.clientRequestId = '';"
        self.assertIn(request_key, run_video)
        self.assertIn("form.append('client_request_id', state.video.clientRequestId);", run_video)
        self.assertIn(accepted, run_video)
        self.assertIn(generation_guard, run_video)
        self.assertIn(rotate, run_video)
        self.assertLess(run_video.index(accepted), run_video.index(generation_guard))
        self.assertLess(run_video.index(generation_guard), run_video.index(rotate))

    def test_happywan_approved_rates_match_website_backend_and_telegram(self):
        backend = _read("happywan_kie.py")
        frontend = _read("web_workspace_frontend/app.js")
        main = _read("main.py")
        self.assertIn(
            'HAPPYWAN_NABEX_TOKENS_PER_SECOND = {"480P": 1, "720P": 2, "1080P": 4}',
            backend,
        )
        self.assertIn(
            "const HAPPYWAN_NABEX_TOKENS_PER_SECOND = { '480P': 1, '720P': 2, '1080P': 4 };",
            frontend,
        )
        self.assertIn("def happywan_tariff_summary()", backend)
        self.assertIn("happywan_tariff_summary()", main)
        self.assertIn("mode=happywan_mode,", main)
        self.assertIn("mode=normalized_mode,", _read("app/routers/web_workspace_api.py"))
        self.assertIn('if mode == "edit":', backend)
        self.assertIn("return input_seconds", backend)
        self.assertIn("Тариф Standard утверждён", main)

        telegram_webapp = _read("webapp_kling.html")
        self.assertIn(
            "Тариф Standard: 480p — 1, 720p — 2, 1080p — 4 токена/сек.",
            telegram_webapp,
        )
        self.assertIn("<h3>HappyWan Standard</h3>", telegram_webapp)
        self.assertNotIn("HappyWan Standard · Preview", telegram_webapp)
        self.assertNotIn("запуск отключён до проверки", telegram_webapp)
        happywan_cost = telegram_webapp.split("if (provider === 'happywan'){", 1)[1].split("if (provider === 'sora')", 1)[0]
        self.assertIn("resolution === '480p' ? 1 : (resolution === '1080p' ? 4 : 2)", happywan_cost)
        self.assertIn("tokens:Math.ceil(seconds * rate)", happywan_cost)
        self.assertIn("['omni','edit','extend'].includes(flow)", happywan_cost)
        self.assertIn("known:false, tokens:null", happywan_cost)
        self.assertIn("happywan_available = HAPPYWAN_GENERATION_ENABLED and happywan_queue_redis_url_allowed() and not happywan_queue_conflicts(HAPPYWAN_QUEUE_NAME)", main)
        self.assertIn("Генерация временно недоступна; токены не списываются.", main)

    def test_happywan_edit_extend_reference_controls_match_telegram_and_workspace(self):
        main = _read("main.py")
        frontend = _read("web_workspace_frontend/app.js")
        backend = _read("happywan_kie.py")
        self.assertIn('"max_images": (50 if flow in {"omni", "edit", "extend"}', main)
        self.assertIn('"max_audios": (10 if flow in {"omni", "edit", "extend"}', main)
        self.assertIn('"max_total_refs": (70 if flow == "omni" else (61 if flow in {"edit", "extend"}', main)
        self.assertIn('if mode_now == "seedance_omni":', main[main.index('if provider_kind == "happywan":', main.index("seedance_input_video_sec = 0.0")):])
        self.assertIn("total_audio_sec = 0.0", main)
        self.assertIn("validate_happywan_telegram_references(", main)
        self.assertIn("def validate_happywan_telegram_references(", backend)
        self.assertIn("fields: ['sourceVideo', 'referenceImages', 'referenceAudios', 'prompt'", frontend)
        self.assertIn("['omni_reference', 'video_edit', 'video_extend'].includes(state.video.mode)", frontend)
        self.assertIn("addUpload('Image references', 'video_referenceImages', 'До 50 изображений дополнительно к исходному видео.'", frontend)
        self.assertIn("addUpload('Audio references', 'video_referenceAudios', 'До 10 MP3/WAV, суммарно до 45 секунд.'", frontend)
        self.assertIn("const aspectRatioField = ['video_edit', 'video_extend'].includes(mode) ? '' : fieldSelect(", frontend)
        workspace_api = _read("app/routers/web_workspace_api.py")
        self.assertIn("validate_happywan_reference_counts(", workspace_api)
        self.assertNotIn("HappyWan Edit / Extend accepts one source video and an optional prompt only.", workspace_api)
        self.assertIn('reference_image_urls=direct_images if mode in {"omni_reference", "reference", "video_edit", "video_extend"} else None', workspace_api)
        self.assertIn('reference_audio_urls=direct_audios if mode in {"omni_reference", "reference", "video_edit", "video_extend"} else None', workspace_api)
        self.assertNotIn("Фото и аудио references не поддерживаются", main)

    def test_happywan_generation_gates_run_before_any_charge_or_provider_submission(self):
        workspace = _read("app/routers/web_workspace_api.py")
        guard, api = workspace.split('@router.post("/video/run")', 1)
        guard = guard.split("def _workspace_happywan_launch_blocker()", 1)[1]
        telegram = _read("main.py").split("async def _seedance_start_generation_from_prompt", 1)[1]
        provider = _read("happywan_kie.py").split("async def run_happywan_video", 1)[1]
        self.assertIn("if not HAPPYWAN_GENERATION_ENABLED:", guard)
        self.assertIn("if not happywan_queue_redis_url_allowed():", guard)
        self.assertIn("if not HAPPYWAN_WORKSPACE_PRODUCTION_ENABLED and not happywan_staging_queue_redis_url_allowed():", guard)
        self.assertLess(api.index("blocker = _workspace_happywan_launch_blocker()"), api.index("prepare_happywan_charge("))
        self.assertLess(telegram.index("if not HAPPYWAN_GENERATION_ENABLED:"), telegram.index("charge_happywan_once"))
        self.assertLess(telegram.index("if not happywan_queue_redis_url_allowed():"), telegram.index("charge_happywan_once"))
        self.assertLess(provider.index("if not HAPPYWAN_GENERATION_ENABLED and not task_id:"), provider.index("submit_happywan("))

    def test_telegram_settings_match_the_supported_model_controls(self):
        main = _read("main.py")
        self.assertIn("_gpt_image_26_settings_inline_kb", main)
        self.assertIn("gi26:quality:", main)
        self.assertIn("gi26:background:", main)
        self.assertIn("gi26:format:", main)
        self.assertIn("_nano_banana_3_settings_inline_kb", main)
        self.assertIn("nb3:res:", main)
        self.assertIn("nb3:aspect:", main)
        self.assertIn("nb3:background:", main)
        self.assertIn("nb3:format:", main)


    def test_seedance25_workspace_is_listed_and_nonproduction_stays_locked(self):
        frontend = _read("web_workspace_frontend/app.js")
        api = _read("app/routers/web_workspace_api.py")
        adapter = _read("seedance_25_kie.py")
        self.assertIn("const SEEDANCE25_PREVIEW = SEEDANCE25_UI_PREVIEW || !['nabex.ru', 'www.nabex.ru'].includes(window.location.hostname);", frontend)
        self.assertIn("name: SEEDANCE25_PREVIEW ? 'Seedance 2.5 · Preview' : 'Seedance 2.5'", frontend)
        self.assertIn("seedance25: {", frontend)
        self.assertIn("'seedance25-480p'", frontend)
        self.assertIn("'seedance25-720p'", frontend)
        self.assertIn("20 480", frontend)
        self.assertIn("state.video.provider === 'seedance25' && SEEDANCE25_PREVIEW", frontend)
        self.assertIn('if provider == "seedance25" and not SEEDANCE25_WORKSPACE_GENERATION_ENABLED:', api)
        self.assertIn("SEEDANCE25_WORKSPACE_GENERATION_ENABLED = _seedance25_workspace_generation_enabled()", api)
        self.assertIn('os.getenv("SEEDANCE25_WORKSPACE_GENERATION_ENABLED", "0").strip() == "1"', api)
        video_run = api.split('@router.post("/video/run")', 1)[1]
        self.assertLess(
            video_run.index('if provider == "seedance25" and not SEEDANCE25_WORKSPACE_GENERATION_ENABLED:'),
            video_run.index("seedance_price_limit = _workspace_seedance_price_limit"),
        )
        self.assertIn("validate_seedance25_prompt(prompt)", api)
        self.assertIn("SEEDANCE25_RETAIL_TOKENS_PER_SEC_NO_VIDEO", adapter)
        self.assertIn('"seedance25-480p": 2.0', adapter)
        self.assertIn('"seedance25-720p": 4.5', adapter)
        self.assertIn("SEEDANCE25_RETAIL_TOKENS_PER_BILLABLE_SEC_WITH_VIDEO", adapter)
        self.assertIn('"seedance25-480p": 1.25', adapter)
        self.assertIn('"seedance25-720p": 2.75', adapter)
        self.assertIn("const omniRate = model === 'seedance25-480p' ? 1.25 : 2.75;", frontend)
        self.assertIn("seedance25_tokens_for_run(", _read("main.py"))
        self.assertIn("seedance25_pricing_breakdown(", api)
        self.assertIn("SEEDANCE25_RETAIL_EXTRA_TOKENS = 1", adapter)
        self.assertIn("const rate = model === 'seedance25-480p' ? 2 : 4.5;", frontend)
        self.assertIn("image/png,image/jpeg", frontend)
        self.assertIn("video/mp4", frontend)
        self.assertIn("До 10 видео MP4, 2–30 сек каждое; суммарно до 30 сек; до 200 МБ на файл.", frontend)
        self.assertIn("До 10 MP3/WAV, 2–30 сек каждый; суммарно до 30 сек; до 15 МБ на файл.", frontend)
        self.assertIn("function isAllowedSeedance25ImageFile(file)", frontend)
        self.assertIn("function isAllowedSeedance25VideoFile(file)", frontend)
        self.assertIn("function limitSeedance25ReferenceFiles(id, files)", frontend)
        self.assertIn("maxCount: 30, maxBytes: 30 * 1024 * 1024", frontend)
        self.assertIn("maxCount: 10, maxBytes: 200 * 1024 * 1024", frontend)
        self.assertIn("maxCount: 10, maxBytes: 15 * 1024 * 1024", frontend)
        self.assertIn("Для Seedance 2.5 video refs доступны только MP4.", frontend)


if __name__ == "__main__":
    unittest.main()
