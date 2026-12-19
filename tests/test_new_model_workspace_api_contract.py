from __future__ import annotations

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _routes(path: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(_source(path))
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            if decorator.func.attr not in {"get", "post"} or not decorator.args:
                continue
            route = decorator.args[0]
            if isinstance(route, ast.Constant) and isinstance(route.value, str):
                found[route.value] = node
    return found


def _is_workspace_protected(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    defaults = list(node.args.defaults) + [item for item in node.args.kw_defaults if item is not None]
    return any("Depends(get_current_workspace_user)" in ast.unparse(value) for value in defaults)


class NewModelWorkspaceApiContractTests(unittest.TestCase):
    def test_generation_routes_exist_and_require_workspace_auth(self):
        routes = _routes("app/routers/web_workspace_api.py")
        for path in ("/image/run", "/video/run", "/music/run"):
            with self.subTest(path=path):
                self.assertIn(path, routes)
                self.assertTrue(
                    _is_workspace_protected(routes[path]),
                    f"{path} must require get_current_workspace_user",
                )

    def test_new_image_models_are_wired_to_workspace_image_api(self):
        source = _source("app/routers/web_workspace_api.py")
        self.assertIn('@router.post("/image/run")', source)
        self.assertIn('provider == "nano_banana_3"', source)
        self.assertIn('provider == "gpt_image_26"', source)
        self.assertIn('@router.get("/image/nano-banana-3/tariffs")', source)
        self.assertIn('@router.get("/image/gpt-image-26/tariffs")', source)

    def test_new_video_models_are_wired_to_workspace_video_api(self):
        source = _source("app/routers/web_workspace_api.py")
        self.assertIn('@router.post("/video/run")', source)
        for provider in ("seedance25", "happywan", "wan3"):
            with self.subTest(provider=provider):
                self.assertIn(f'provider == "{provider}"', source)
        self.assertIn('model == "kling-3.0-new"', source)

    def test_sunoapi_is_wired_to_authenticated_music_api(self):
        source = _source("app/routers/web_workspace_api.py")
        routes = _routes("app/routers/web_workspace_api.py")
        self.assertIn("/music/run", routes)
        self.assertTrue(_is_workspace_protected(routes["/music/run"]))
        self.assertIn("SUNOAPI_API_KEY", source)
        self.assertIn('_workspace_sunoapi_generate_task(', source)
        self.assertIn('@router.get("/music/task-status")', source)

    def test_api_router_is_mounted_by_the_application(self):
        main = _source("main.py")
        self.assertIn("app.include_router(workspace_router)", main)

    def test_legacy_kling_kie_route_is_not_promoted_as_public_api(self):
        contract = _source("docs/NEW_MODELS_API.md")
        self.assertIn("not included as a supported public integration contract yet", contract)
        self.assertIn("idempotent charge/refund", contract)


if __test__ == "__main__":
    unittest.main()
