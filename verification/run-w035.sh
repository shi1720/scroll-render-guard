#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 4 ]]; then
  echo "Usage: $0 {--appdir EXTRACTED_APPDIR|--renderer NATIVE_BINARY} MESH_DIRECTORY EXPERIMENT_PARENT_DIRECTORY" >&2
  exit 2
fi

here="$(cd "$(dirname "$0")" && pwd)"
mode="$1"
case "$mode" in
  --appdir)
    renderer="$(cd "$2" && pwd)"
    executable=("$renderer/AppRun" vc_render_tifxyz)
    ;;
  --renderer)
    renderer="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
    executable=("$renderer")
    ;;
  *)
    echo "Expected --appdir or --renderer" >&2
    exit 2
    ;;
esac
mesh="$(cd "$3" && pwd)"
parent="$(cd "$4" && pwd)"
run="$(mktemp -d "$parent/w035.XXXXXXXX")"
printf 'Experiment directory %s\n' "$run"

volume=s3://vesuvius-challenge-open-data/PHerc0139/volumes/20250728140407-9.362um-1.2m-113keV-masked.zarr
options=(--volume "$volume" --segmentation "$mesh" --group-idx 0 --scale 1
  --num-slices 5 --slice-step 1 --voxel-size 9.362 --voxel-unit micrometer
  --zarr-compressor none --cache-gb 1)
crop=(--crop-x 2800 --crop-y 2500 --crop-width 256 --crop-height 256)

raw() {
  "${executable[@]}" "${options[@]}" "${crop[@]}" "$@"
}
guarded() {
  python3 "$here/../render_guard.py" "$mode" "$renderer" "${options[@]}" --crop 2800 2500 256 256 "$@"
}
step() {
  local label="$1"
  shift
  printf '%s\n' "$label"
  if ! "$@" >"$run/$label.log" 2>&1; then
    tail -40 "$run/$label.log" >&2
    exit 1
  fi
}

step 01-original raw --zarr-output "$run/original.zarr"
cp -a "$run/original.zarr" "$run/unguarded.zarr"
step 02-unguarded-resume raw --zarr-output "$run/unguarded.zarr" --flip-normals --resume
step 03-clean-flipped raw --zarr-output "$run/flipped.zarr" --flip-normals
cp -a "$run/original.zarr" "$run/mixed.zarr"
rm "$run/mixed.zarr/0/0/0/0"
step 04-unguarded-partial-resume raw --zarr-output "$run/mixed.zarr" --flip-normals --resume
step 05-guarded guarded --output "$run/guarded.zarr"

printf '%s\n' 06-guarded-refusal
set +e
guarded --output "$run/guarded.zarr" --flip-normals >"$run/06-guarded-refusal.log" 2>&1
status=$?
set -e
if [[ "$status" != 2 ]] || ! grep -F 'Render recipe differs in options.flip-normals.' "$run/06-guarded-refusal.log"; then
  cat "$run/06-guarded-refusal.log" >&2
  exit 1
fi

python3 "$here/check-w035.py" checkpoint "$run"
printf '%s\n' 'Removing one level-0 chunk created by this experiment to simulate an interrupted render.'
rm "$run/guarded.zarr/0/0/0/0"
step 07-guarded-resume guarded --output "$run/guarded.zarr"
python3 "$here/check-w035.py" results "$run" | tee "$run/results.json"
