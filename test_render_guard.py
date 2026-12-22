import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


GUARD = Path(__file__).with_name("render_guard.py")
FAKE = """
import json
from pathlib import Path
import sys
import time

args = sys.argv[1:]
output = Path(args[args.index("--zarr-output") + 1])
output.mkdir(exist_ok=True)
with output.with_suffix(".calls").open("a") as stream:
    stream.write(json.dumps(args) + "\\n")
if output.with_suffix(".hold").exists():
    deadline = time.monotonic() + 10
    while output.with_suffix(".hold").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
"""


class RenderGuardTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mesh = self.root / "mesh"
        self.mesh.mkdir()
        for name in ("meta.json", "x.tif", "y.tif", "z.tif"):
            (self.mesh / name).write_bytes(name.encode())
        self.renderer = self.root / "renderer"
        self.renderer.write_text(f"#!{sys.executable}\n{FAKE}", encoding="utf-8")
        self.renderer.chmod(0o755)
        self.output = self.root / "test.zarr"
        self.calls = self.output.with_suffix(".calls")
        self.recipe = self.output.with_name("test.zarr.render-recipe.json")
        self.command = [
            sys.executable, str(GUARD), "--renderer", str(self.renderer),
            "--volume", "s3://volume/test.zarr", "--segmentation", str(self.mesh),
            "--output", str(self.output), "--group-idx", "0", "--scale", "1",
        ]

    def run_guard(self, *extra):
        return subprocess.run([*self.command, *extra], capture_output=True, text=True, timeout=15)

    def test_first_run_and_resume_with_different_cache(self):
        self.assertEqual(self.run_guard("--cache-gb", "1").returncode, 0)
        self.assertEqual(self.run_guard("--cache-gb", "2").returncode, 0)
        initial, resume = map(json.loads, self.calls.read_text().splitlines())
        self.assertNotIn("--resume", initial)
        self.assertIn("--resume", resume)
        self.assertEqual(json.loads(self.recipe.read_text())["schema"], 1)

    def test_changed_settings_do_not_invoke_renderer(self):
        self.assertEqual(self.run_guard("--crop", "0", "0", "16", "16").returncode, 0)
        for options, field in (
            (["--crop", "1", "0", "16", "16"], "options.crop-x"),
            (["--crop", "0", "0", "16", "16", "--flip-normals"], "options.flip-normals"),
        ):
            with self.subTest(field=field):
                result = self.run_guard(*options)
                self.assertEqual(result.returncode, 2)
                self.assertIn(field, result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_mesh_replacement_and_mask_are_rejected(self):
        self.assertEqual(self.run_guard().returncode, 0)
        (self.mesh / "z.tif").write_bytes(b"updated geometry")
        (self.mesh / "mask.tif").write_bytes(b"new mask")
        result = self.run_guard()
        self.assertEqual(result.returncode, 2)
        self.assertIn("mesh.z.tif", result.stderr)
        self.assertIn("mesh.mask.tif", result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_renderer_change_is_rejected(self):
        self.assertEqual(self.run_guard().returncode, 0)
        self.renderer.write_text(self.renderer.read_text() + "\n# new binary", encoding="utf-8")
        result = self.run_guard()
        self.assertEqual(result.returncode, 2)
        self.assertIn("renderer.binary", result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_existing_outputs_require_readable_recipe(self):
        self.output.mkdir()
        result = self.run_guard()
        self.assertEqual(result.returncode, 2)
        self.assertIn("without a saved recipe", result.stderr)
        self.recipe.write_text("{", encoding="utf-8")
        result = self.run_guard()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Cannot read saved recipe", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_recorded_recipe_can_restart_when_output_was_not_created(self):
        self.assertEqual(self.run_guard().returncode, 0)
        self.output.rmdir()
        self.assertEqual(self.run_guard().returncode, 0)
        self.assertNotIn("--resume", self.calls.read_text())

    def test_second_writer_cannot_enter_during_render(self):
        hold = self.output.with_suffix(".hold")
        hold.touch()
        with subprocess.Popen(self.command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as first:
            try:
                deadline = time.monotonic() + 5
                while not self.calls.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(self.calls.exists())
                result = self.run_guard()
                self.assertEqual(result.returncode, 2)
                self.assertIn("already running", result.stderr)
            finally:
                hold.unlink()
            self.assertEqual(first.wait(timeout=10), 0)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
