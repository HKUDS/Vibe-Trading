#!/usr/bin/env bash
# Run natively on the target OS/CPU. uv-managed CPython is relocatable.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
repo="$(cd ../.. && pwd)"
case "$(uname -s)" in Darwin|Linux) ;; *) exit 2 ;; esac
# uv embeds its install prefix in CPython and console scripts. Keep the
# disposable prefix independent of the checkout, HOME and per-user TMPDIR.
work=$(mktemp -d /tmp/runtime.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
export UV_PYTHON_INSTALL_DIR="$work/python"
uv python install 3.12 --no-bin
mv "$work"/python/cpython-3.12.* "$work/backend"
rm -f "$work/backend/lib/python3.12/EXTERNALLY-MANAGED"
python="$work/backend/bin/python3.12"
uv pip install --python "$python" --require-hashes --only-binary :all: -r "$repo/requirements-lock.txt"
# Install by distribution name so direct_url.json cannot expose the checkout.
uv build --wheel --out-dir "$work/wheels" "$repo"
uv pip install --python "$python" --no-deps --no-index --find-links "$work/wheels" vibe-trading-ai
uv pip check --python "$python"
(cd "$work" && "$python" -I -B "$root/scripts/prepare-bytecode.py" "$work/backend")
if [[ $(uname -s) == Darwin ]]; then
  (cd "$work" && "$python" -I -B "$root/scripts/compact-mac-runtime.py" "$work/backend")
  "$python" -I -B "$root/scripts/check-mac-runtime.py"
fi
"$python" -I -B "$root/scripts/check-build-paths.py" "$work/backend"
mkdir -p runtime
if [[ -d runtime/backend ]]; then mv runtime/backend "$work/old"; fi
mv "$work/backend" runtime/backend
