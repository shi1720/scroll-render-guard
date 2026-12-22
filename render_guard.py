#!/usr/bin/env python3
"""Guard vc_render_tifxyz Zarr resumes with a record of the render inputs."""

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


REQUIRED_MESH_FILES = ("meta.json", "x.tif", "y.tif", "z.tif")
RENDER_FLAGS = (
    "group_idx", "scale", "num_slices", "slice_step",
    "surface_interpolation", "voxel_size", "voxel_unit", "zarr_compressor",
)


class GuardError(Exception):
    """The render cannot safely start or resume."""


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return number


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    executable = parser.add_mutually_exclusive_group(required=True)
    executable.add_argument("--renderer", type=Path, help="native vc_render_tifxyz binary")
    executable.add_argument("--appdir", type=Path, help="extracted VC3D Linux AppImage directory")
    parser.add_argument("--volume", required=True, help="published S3 OME-Zarr URI")
    parser.add_argument("--segmentation", required=True, type=Path, help="tifxyz mesh directory")
    parser.add_argument("--output", required=True, type=Path, help="destination ending in .zarr")
    parser.add_argument("--group-idx", required=True, type=int)
    parser.add_argument("--scale", required=True, type=positive_float)
    parser.add_argument("--num-slices", type=int, default=1)
    parser.add_argument("--slice-step", type=positive_float, default=1.0)
    parser.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    parser.add_argument("--flip-normals", action="store_true")
    parser.add_argument("--surface-interpolation", choices=("bicubic", "linear"), default="bicubic")
    parser.add_argument("--voxel-size", type=positive_float)
    parser.add_argument(
        "--voxel-unit", choices=("nanometer", "micrometer", "millimeter", "meter"),
        default="nanometer",
    )
    parser.add_argument("--zarr-compressor", choices=("blosc", "zstd", "gzip", "lz4", "none"), default="blosc")
    parser.add_argument("--cache-gb", type=int)
    args = parser.parse_args()
    if args.group_idx < 0 or args.num_slices < 1:
        parser.error("--group-idx must be nonnegative and --num-slices must be positive")
    if args.cache_gb is not None and args.cache_gb < 1:
        parser.error("--cache-gb must be positive")
    if args.crop and (min(args.crop[:2]) < 0 or min(args.crop[2:]) < 1):
        parser.error("crop offsets must be nonnegative and dimensions must be positive")
    if args.output.suffix != ".zarr":
        parser.error("--output must end in .zarr")
    args.volume = args.volume.rstrip("/")
    if not re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]*/[A-Za-z0-9_./-]+\.zarr", args.volume):
        parser.error("--volume must be a plain s3://bucket/path.zarr URI")
    return args


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def renderer(args):
    if args.appdir is not None:
        appdir = args.appdir.resolve(strict=True)
        launcher = appdir / "AppRun"
        binary = appdir / "usr/bin/vc_render_tifxyz"
        command = [str(launcher), "vc_render_tifxyz"]
        return command, {"binary": sha256(binary), "app_run": sha256(launcher)}
    binary = args.renderer.resolve(strict=True)
    return [str(binary)], {"binary": sha256(binary)}


def snapshot_mesh(source, destination):
    destination.mkdir()
    names = list(REQUIRED_MESH_FILES)
    if (source / "mask.tif").exists():
        names.append("mask.tif")
    hashes = {}
    for name in names:
        target = destination / name
        shutil.copyfile(source / name, target)
        hashes[name] = sha256(target)
    return hashes


def build_options(args):
    options = {flag.replace("_", "-"): getattr(args, flag) for flag in RENDER_FLAGS}
    if args.crop:
        options.update(zip(("crop-x", "crop-y", "crop-width", "crop-height"), args.crop))
    options["flip-normals"] = args.flip_normals
    return options


def changed_fields(previous, current, path=""):
    if isinstance(previous, dict) and isinstance(current, dict):
        for key in sorted(previous.keys() | current.keys()):
            yield from changed_fields(previous.get(key), current.get(key), f"{path}.{key}" if path else key)
    elif previous != current:
        yield path or "manifest"


def record_recipe(path, output, recipe):
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if output.exists():
            raise GuardError(f"{output} already exists without a saved recipe. Choose a new output path.")
    except (ValueError, UnicodeError) as error:
        raise GuardError(f"Cannot read saved recipe at {path}. Choose a new output path.") from error
    else:
        if stored != recipe:
            fields = ", ".join(changed_fields(stored, recipe))
            raise GuardError(f"Render recipe differs in {fields}. Choose a new output path.")
        return True

    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            json.dump(recipe, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return False


def render(args):
    output = args.output.resolve()
    source = args.segmentation.resolve(strict=True)
    if output == source or source in output.parents or output in source.parents:
        raise GuardError("The mesh and output must be in separate directories.")
    if output.exists() and not output.is_dir():
        raise GuardError(f"{output} is not a directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = output.with_name(output.name + ".render-recipe.json")
    lock_path = output.with_name(output.name + ".render.lock")
    with lock_path.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise GuardError(f"A guarded render is already running for {output}.") from error

        command, renderer_files = renderer(args)
        with tempfile.TemporaryDirectory(prefix="scroll-render-") as staging:
            mesh = Path(staging) / source.name
            options = build_options(args)
            recipe = {
                "schema": 1,
                "volume": args.volume,
                "mesh": snapshot_mesh(source, mesh),
                "renderer": renderer_files,
                "options": options,
            }
            resuming = record_recipe(manifest, output, recipe)
            command += [
                "--volume", args.volume,
                "--segmentation", str(mesh),
                "--zarr-output", str(output),
            ]
            for flag, value in options.items():
                if value is True:
                    command.append(f"--{flag}")
                elif value is not None and value is not False:
                    command.extend((f"--{flag}", str(value)))
            if args.cache_gb is not None:
                command.extend(("--cache-gb", str(args.cache_gb)))
            if resuming and output.exists():
                command.append("--resume")
            result = subprocess.run(command, pass_fds=(lock.fileno(),), check=False)
            return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main():
    try:
        return render(parse_args())
    except KeyboardInterrupt:
        return 130
    except (GuardError, OSError) as error:
        print(f"render_guard: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
