import ast
import pathlib
import unittest
from io import BytesIO
from typing import List, Tuple
from PIL import Image

def baseline_grid(image_items: List[Tuple[bytes, str]]) -> bytes:
    """Create a 2x2 preview grid for the Telegram gallery."""
    from PIL import Image, ImageDraw  # type: ignore

    if not image_items:
        raise RuntimeError("no images for grid")

    thumbs = []
    cell = 768
    gap = 10
    bg = (18, 18, 18)

    for idx, (payload, _ext) in enumerate(image_items[:4], start=1):
        img = Image.open(BytesIO(payload)).convert("RGB")
        img.thumbnail((cell, cell), Image.LANCZOS)
        canvas = Image.new("RGB", (cell, cell), bg)
        x = (cell - img.width) // 2
        y = (cell - img.height) // 2
        canvas.paste(img, (x, y))
        draw = ImageDraw.Draw(canvas)
        badge = f"#{idx}"
        draw.rounded_rectangle((16, 16, 92, 62), radius=12, fill=(0, 0, 0))
        draw.text((30, 27), badge, fill=(255, 255, 255))
        thumbs.append(canvas)

    while len(thumbs) < 4:
        thumbs.append(Image.new("RGB", (cell, cell), bg))

    w = cell * 2 + gap
    h = cell * 2 + gap
    grid = Image.new("RGB", (w, h), bg)
    positions = [(0, 0), (cell + gap, 0), (0, cell + gap), (cell + gap, cell + gap)]
    for img, pos in zip(thumbs[:4], positions):
        grid.paste(img, pos)

    out = BytesIO()
    grid.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()

class GalleryTests(unittest.TestCase):
    def test_grid_matches_previous_pixels(self):
        tree = ast.parse((pathlib.Path(__file__).resolve().parents[1] / "worker_workspace_image.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_make_midjourney_grid")
        env = dict(BytesIO=BytesIO, List=List, Tuple=Tuple)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "<grid>", "exec"), env)
        items = []
        for size, color in [((1600, 900), "red"), ((400, 900), "blue"), ((768, 768), "green"), ((1200, 1600), "yellow")]:
            with Image.new("RGB", size, color) as im:
                out = BytesIO()
                im.save(out, format="PNG")
                items.append((out.getvalue(), "png"))
        for count in range(1, 5):
            self.assertEqual(env["_make_midjourney_grid"](items[:count]), baseline_grid(items[:count]))
        mixed = []
        for mode, fmt in [("RGB", "JPEG"), ("RGBA", "PNG"), ("L", "PNG"), ("P", "PNG")]:
            with Image.new(mode, (2401, 1351)) as im:
                im.paste("red" if mode == "RGB" else 1, (0, 0, 1200, 800))
                out = BytesIO()
                im.save(out, format=fmt)
                mixed.append((out.getvalue(), fmt))
        self.assertEqual(env["_make_midjourney_grid"](mixed), baseline_grid(mixed))
        with self.assertRaises(RuntimeError):
            env["_make_midjourney_grid"]([])

    def test_originals_retained_for_fallback(self):
        tree = ast.parse((pathlib.Path(__file__).resolve().parents[1] / "worker_workspace_image.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "process_telegram_midjourney_job")
        block = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and isinstance(n.test, ast.Name) and n.test.id == "session_token" and any(isinstance(x, ast.Expr) and isinstance(x.value, ast.Call) and isinstance(x.value.func, ast.Attribute) and x.value.func.attr == "clear" for x in n.body))
        code = compile(ast.Module(body=[block], type_ignores=[]), "<release>", "exec")
        for token in ("session", None, ""):
            items = [(b"original", "jpg")]
            env = dict(session_token=token, image_items=items, payload=b"original")
            exec(code, env)
            self.assertEqual(items, [] if token else [(b"original", "jpg")])
            self.assertEqual(env["payload"], b"" if token else b"original")
