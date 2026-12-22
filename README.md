# Scroll Render Guard

Resume a VC3D surface render only when the requested settings and input files match the render that created the output. The guard runs `vc_render_tifxyz` and writes a normal OME-Zarr. It stores the render recipe in a JSON file beside the output.

A VC3D resume can reuse every existing chunk after `--flip-normals` changes the requested slice ordering. When only part of the base level exists, the same operation can mix chunks with opposite orientations in one volume. Ink detection expects a consistent depth axis across the surface.

## Run a guarded render

Use Python 3.11 or newer on Linux or macOS and a current [VC3D release](https://github.com/ScrollPrize/villa/releases). The guard uses only the Python standard library. Pass `--renderer` with a native `vc_render_tifxyz` path or `--appdir` with the directory produced by extracting the official Linux AppImage with `--appimage-extract`.

```bash
python3 render_guard.py \
  --renderer /path/to/vc_render_tifxyz \
  --volume s3://vesuvius-challenge-open-data/PHerc0139/volumes/20250728140407-9.362um-1.2m-113keV-masked.zarr \
  --segmentation mesh --output w035.zarr \
  --group-idx 0 --scale 1 --num-slices 5 --slice-step 1 \
  --crop 2800 2500 256 256 --voxel-size 9.362 --voxel-unit micrometer \
  --flip-normals --cache-gb 1
```

Run the same command after an interrupted render. Changing `--cache-gb` is fine. For a different mesh, crop, orientation, or renderer, give it a new output path. Keep `<output>.render-recipe.json` beside the Zarr if you move it. An output created outside the guard needs a fresh destination. The `<output>.render.lock` file can stay beside the output between renders.

The recipe records the source volume URI, the geometry and optional mask bytes, the renderer executable, and the supported render settings. The guard snapshots the tifxyz files before starting the renderer. It writes the recipe durably before any chunks are written and holds an exclusive lock during the render. You can inspect the input hashes and settings in the JSON file.

The supported workflow is a single CPU renderer, one tifxyz surface, a published S3 source volume, and a local file system that supports file locking. Keep the released renderer bundle intact and use a stable source volume URI. The guard compares render inputs. VC3D still controls Zarr chunk writing, chunk reuse, and pyramid generation.

## Reproduce on PHerc. 0139, w035

The experiment uses a 256 × 256 crop with five slices at 9.362 µm from the public native-resolution CT scan. The workflow and input are described in the [Vesuvius Challenge ink detection tutorial](https://scrollprize.org/tutorial5#render-your-segment-at-9-µm).

```bash
mkdir -p mesh runs
mesh_url=https://vesuvius-challenge-open-data.s3.us-east-1.amazonaws.com/PHerc0139/segments/20260317000000-w035_2026031718/mesh/20260317000000-on-20250728140407-9.362um.tifxyz
for name in x.tif y.tif z.tif meta.json; do
  curl -fLsS "$mesh_url/$name" -o "mesh/$name" || exit
done

python3 -m unittest -v
verification/run-w035.sh --renderer /path/to/vc_render_tifxyz mesh runs
```

The experiment creates a fresh directory under `runs`. It uses uncompressed level-0 chunks so a standard-library checker can compare every sample. It removes one of its own disposable chunks to simulate an incomplete render. The measured output is in `verification/results.json`.

| Resume experiment | Result |
| --- | --- |
| Changed orientation into a complete output without the guard | All four original chunks were reused. A clean render of the requested orientation changed 259,958 of 327,680 samples (79.333%). |
| Changed orientation into an incomplete output without the guard | One chunk used the new orientation and three kept the previous orientation. |
| Changed orientation with the guard | Exit code 2. All four original chunks were preserved. |
| Same settings with one missing chunk and the guard | The missing chunk was rebuilt. All four chunks matched the original bytes. |

Executed with the official [VC3D build fe34a74](https://github.com/ScrollPrize/villa/releases/tag/vc3d-archive-latest-491362430) on macOS arm64. The release ZIP SHA-256 was `f3066f8f2579b29c347f40b25b34580bb34e5e0cce4fb603a7a8d20e697b63fc`.

## Data credit

Verification used *Vesuvius Challenge – CT Scans of Herculaneum Papyri* by Giorgio Angelotti, Stephen Parsons, Sean Johnson, Elian Rafael Dal Prà, Johannes Rudolph, Paul Tafforeau, Alessandro Mirone, Paul Henderson, Hendrik Schilling, Forrest McDonald, David Josey, Youssef Nader, C. Seth Parker, and W. Brent Seales. [Dataset and license](https://scrollprize.org/data#how-to-cite).
