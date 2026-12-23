import json
import unittest
from unittest.mock import patch

import httpx

from app.services.eleven_tts import ElevenTTS, KIE_TTS_VOICES, KIE_TTS_VOICE_UNAVAILABLE


class ElevenTTSContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_voice_cannot_create_a_kie_task(self):
        with patch("app.services.eleven_tts.httpx.AsyncClient") as client:
            with self.assertRaisesRegex(ValueError, KIE_TTS_VOICE_UNAVAILABLE):
                await ElevenTTS(api_key="mock-key").tts(
                    text="Проверка", voice_id="gJEfHTTiifXEDmO687lC",
                    model_id="eleven_turbo_v2_5", output_format="mp3_44100_128",
                )
        client.assert_not_called()

    async def test_catalog_voice_can_submit_and_retrieve_output_for_both_models(self):
        client_factory = httpx.AsyncClient
        voice = KIE_TTS_VOICES[0]["voice_id"]
        for model, provider_model in (
            ("eleven_turbo_v2_5", "elevenlabs/text-to-speech-turbo-2-5"),
            ("eleven_multilingual_v2", "elevenlabs/text-to-speech-multilingual-v2"),
        ):
            with self.subTest(model=model):
                requests = []

                def respond(request):
                    requests.append((request.method, request.url.path))
                    if request.url.path == "/api/v1/jobs/createTask":
                        body = json.loads(request.content)
                        self.assertEqual(body["model"], provider_model)
                        self.assertEqual(body["input"]["voice"], voice)
                        if model == "eleven_turbo_v2_5":
                            self.assertEqual(body["input"]["language_code"], "ru")
                        else:
                            self.assertNotIn("language_code", body["input"])
                        return httpx.Response(200, json={"code": 200, "data": {"taskId": "tts-fixture"}})
                    if request.url.path == "/api/v1/jobs/recordInfo":
                        self.assertEqual(request.url.params["taskId"], "tts-fixture")
                        return httpx.Response(200, json={"code": 200, "data": {
                            "state": "success", "resultJson": '{"resultUrls":["https://audio.test/result.mp3"]}',
                        }})
                    self.assertEqual(request.url.host, "audio.test")
                    self.assertNotIn("Authorization", request.headers)
                    return httpx.Response(200, content=b"test audio")

                transport = httpx.MockTransport(respond)
                with patch("app.services.eleven_tts.httpx.AsyncClient",
                           side_effect=lambda **kwargs: client_factory(transport=transport, **kwargs)):
                    audio = await ElevenTTS(api_key="mock-key").tts(
                        text="Проверка", voice_id=voice, model_id=model, output_format="mp3_44100_128",
                        language_code="ru",
                    )

                self.assertEqual(audio, b"test audio")
                self.assertEqual(requests, [
                    ("POST", "/api/v1/jobs/createTask"), ("GET", "/api/v1/jobs/recordInfo"),
                    ("GET", "/result.mp3"),
                ])
