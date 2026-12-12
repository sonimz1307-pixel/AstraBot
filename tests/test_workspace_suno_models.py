import pathlib
import unittest
from unittest.mock import AsyncMock, patch

from app.routers import web_workspace_api as workspace


ROOT = pathlib.Path(__file__).resolve().parents[1]


class WorkspaceSunoModelTests(unittest.IsolatedAsyncioTestCase):
    def test_current_v6_models_and_legacy_models_are_accepted(self):
        for model in ("V6", "V6_WILD", "V6_MINI", "V4_5", "V5"):
            with self.subTest(model=model):
                self.assertEqual(workspace._normalize_suno_model(model), model)

    def test_unknown_model_uses_existing_legacy_fallback(self):
        self.assertEqual(workspace._normalize_suno_model("unknown"), "V4_5")

    async def test_v6_mini_is_forwarded_to_sunoapi_without_network(self):
        with patch.object(
            workspace,
            "_workspace_sunoapi_create_task",
            new=AsyncMock(return_value="fixture-suno-task"),
        ) as create:
            task_id = await workspace._workspace_sunoapi_generate_task(
                prompt="A calm instrumental piano piece",
                custom_mode=False,
                instrumental=True,
                model="V6_MINI",
                style="ambient piano",
            )

        self.assertEqual(task_id, "fixture-suno-task")
        create.assert_awaited_once()
        path, payload = create.await_args.args
        self.assertEqual(path, "generate")
        self.assertEqual(payload["model"], "V6_MINI")
        self.assertEqual(payload["customMode"], False)
        self.assertTrue(payload["instrumental"])
        self.assertEqual(payload["style"], "ambient piano")

    async def test_v6_idea_mode_fills_style_and_omits_custom_controls(self):
        with patch.object(workspace, "_workspace_sunoapi_create_task", new_callable=AsyncMock) as create:
            await workspace._workspace_sunoapi_generate_task(
                prompt="An acoustic guitar with soft verses",
                custom_mode=False,
                instrumental=False,
                model="V6",
                title="Local title",
                negative_tags="heavy metal",
                vocal_gender="f",
                style_weight=0.65,
                weirdness_constraint=0.65,
                audio_weight=0.65,
            )
        create.assert_awaited_once()
        self.assertEqual(create.await_args.args, ("generate", {
            "prompt": "An acoustic guitar with soft verses",
            "customMode": False,
            "instrumental": False,
            "model": "V6",
            "style": "Follow the musical style described in the prompt",
        }))

    async def test_v6_lyrics_mode_keeps_custom_controls_with_no_style(self):
        with patch.object(workspace, "_workspace_sunoapi_create_task", new_callable=AsyncMock) as create:
            await workspace._workspace_sunoapi_generate_task(
                prompt="[Verse]\nBy the old river",
                custom_mode=True,
                instrumental=False,
                model="V6_WILD",
                title="The River",
                negative_tags="heavy metal",
                vocal_gender="f",
                style_weight=0,
            )
        create.assert_awaited_once()
        self.assertEqual(create.await_args.args, ("generate", {
            "lyrics": "[Verse]\nBy the old river",
            "customMode": True,
            "instrumental": False,
            "model": "V6_WILD",
            "title": "The River",
            "negativeTags": "heavy metal",
            "vocalGender": "f",
            "styleWeight": 0,
        }))

    async def test_legacy_generation_still_passes_prompt_and_existing_fields(self):
        with patch.object(workspace, "_workspace_sunoapi_create_task", new_callable=AsyncMock) as create:
            await workspace._workspace_sunoapi_generate_task(
                prompt="A fixture idea", custom_mode=False, instrumental=False,
                model="V5", title="Legacy", style_weight=0.65,
            )
        create.assert_awaited_once()
        self.assertEqual(create.await_args.args, ("generate", {
            "prompt": "A fixture idea",
            "customMode": False,
            "instrumental": False,
            "model": "V5",
            "title": "Legacy",
            "styleWeight": 0.65,
        }))

    def test_music_studio_exposes_v6_models_and_keeps_legacy_options(self):
        source = (ROOT / "web_workspace_frontend" / "app.js").read_text(encoding="utf-8")
        for model in ("V6", "V6_WILD", "V6_MINI", "V4_5", "V5"):
            with self.subTest(model=model):
                self.assertIn(f'<option value="{model}"', source)
                self.assertIn(f"'{model}'", source)


if __name__ == "__main__":
    unittest.main()
