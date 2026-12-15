#!/usr/bin/env bash
# ci_grep_gates.sh — repo-wide safety floor enforced in CI.
#
# Gates run sequentially; any failure exits non-zero and names the
# offending files. Run locally before pushing:
#
#     bash tools/ci_grep_gates.sh
#
# CONTRIBUTING.md references this script as the source of truth for the
# pre-commit / CI safety checks (do NOT inline these patterns elsewhere —
# update this file and let CI fan it out).
#
# Gates:
#   (a) No `yaml.load(` calls that bypass `safe_load` (RCE risk).
#   (b) No literal "WorldQuant" anywhere (trademark; spec.md §License).
#   (c) No per-stock-code data leaking into the wiki/alpha-library tree
#       (spec.md §"Vendor 数据 ToS").
#   (d) No deprecated `datetime.utcnow(` usage or bare `datetime.now()` calls
#       in Python sources; `datetime.now(timezone.utc)` is allowed.
#   (e) No raw `os.getenv` / `os.environ.get` / `os.environ["KEY"]` reads
#       outside the centralized config layer (`agent/src/config/`).
#       AST-based; uses `tools/ci_env_var_gate.py`.
#   (f) No process-wide os patches in tests.
#   (g) No internal documents in the Git index, even if force-added.
#       Uses `tools/ci_private_files_gate.py`; ignored local files are allowed.
#
# Exclusions: .git, node_modules, __pycache__, .venv, dist, build, this
# script itself. The HTML scan in (c) is scoped to wiki/alpha-library/**
# because hero banners in wiki/home/*.html legitimately mention a single
# example ticker — the gate exists to catch *bulk* data dumps, not prose.

set -u
set -o pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

RED=$'\033[0;31m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[0;33m'
NC=$'\033[0m'

FAILED=0
SELF="tools/ci_grep_gates.sh"
EXCLUDE_DIRS=(--exclude-dir=.git --exclude-dir=node_modules --exclude-dir=__pycache__ --exclude-dir=.venv --exclude-dir=dist --exclude-dir=build --exclude-dir=.pytest_cache --exclude-dir=.ruff_cache)

# -------------------------------------------------------------- gate (a)
echo "[gate a] no unsafe yaml.load() ..."
A_HITS=$(grep -rn --include='*.py' "${EXCLUDE_DIRS[@]}" 'yaml\.load(' . 2>/dev/null \
    | grep -v 'safe_load' \
    | grep -v "$SELF" \
    || true)
if [ -n "$A_HITS" ]; then
    echo "${RED}FAIL${NC}: yaml.load() without safe_load:"
    echo "$A_HITS"
    FAILED=1
else
    echo "${GREEN}ok${NC}"
fi

# -------------------------------------------------------------- gate (b)
# docs/ is excluded: those are internal planning docs that discuss the
# trademark policy itself (e.g. "the string 'WorldQuant' must not appear in
# user-facing artifacts"). Gate (g) prevents these local documents from
# being tracked. This gate's target is source code,
# READMEs, HTML/JSON manifests, and the wiki.
echo "[gate b] no 'WorldQuant' trademark string in shipped artifacts ..."
B_HITS=$(grep -rni --include='*.py' --include='*.md' --include='*.html' --include='*.json' \
    "${EXCLUDE_DIRS[@]}" --exclude-dir=docs 'worldquant' . 2>/dev/null \
    | grep -v "$SELF" \
    || true)
if [ -n "$B_HITS" ]; then
    echo "${RED}FAIL${NC}: literal 'WorldQuant' found (use 'Kakushadze 101 Formulaic Alphas'):"
    echo "$B_HITS"
    FAILED=1
else
    echo "${GREEN}ok${NC}"
fi

# -------------------------------------------------------------- gate (c)
echo "[gate c] no per-stock-code data in wiki/alpha-library ..."
if [ -d "wiki" ]; then
    # CN A-share style: 6 digits + .SH/.SZ/.BJ — scan json/csv anywhere in wiki/,
    # html only inside wiki/alpha-library (marketing pages elsewhere may show
    # one example ticker in prose).
    C_HITS_JSON_CSV=$(grep -rEn --include='*.json' --include='*.csv' \
        "${EXCLUDE_DIRS[@]}" '[0-9]{6}\.(SH|SZ|BJ)|[A-Z]{1,5}\.US' wiki/ 2>/dev/null || true)
    C_HITS_HTML=""
    if [ -d "wiki/alpha-library" ]; then
        C_HITS_HTML=$(grep -rEn --include='*.html' \
            "${EXCLUDE_DIRS[@]}" '[0-9]{6}\.(SH|SZ|BJ)|[A-Z]{1,5}\.US' wiki/alpha-library/ 2>/dev/null || true)
    fi
    C_HITS="$C_HITS_JSON_CSV"
    if [ -n "$C_HITS_HTML" ]; then
        C_HITS="${C_HITS}${C_HITS:+$'\n'}${C_HITS_HTML}"
    fi
    if [ -n "$C_HITS" ]; then
        echo "${RED}FAIL${NC}: per-stock-code data found in wiki/ (spec.md §Vendor 数据 ToS):"
        echo "$C_HITS"
        FAILED=1
    else
        echo "${GREEN}ok${NC}"
    fi
else
    echo "${YELLOW}skip${NC}: no wiki/ directory"
fi

# -------------------------------------------------------------- gate (d)
echo "[gate d] no deprecated datetime.utcnow() / bare datetime.now() calls ..."
TARGET_FILES=(
  agent/api_server.py
  agent/src/product/context.py
  agent/src/api/system_routes.py
  agent/src/channels/mochat.py
  agent/src/goal/store.py
  agent/src/session/models.py
  agent/src/run_store/node.py
  agent/src/tools/lockup_expiry_tool.py
  agent/src/trading/connectors/dhan/sdk.py
  agent/src/trading/connectors/shoonya/sdk.py
)
D_HITS=$(grep -Hn -E 'datetime\.utcnow\(|datetime\.now\(' "${TARGET_FILES[@]}" 2>/dev/null \
    | grep -v "$SELF" \
    | grep -vE 'datetime\.now\([^)]*(timezone\.utc|tz=timezone\.utc)' \
    || true)
if [ -n "$D_HITS" ]; then
    echo "${RED}FAIL${NC}: deprecated datetime.utcnow() or bare datetime.now() found:"
    echo "$D_HITS"
    FAILED=1
else
    echo "${GREEN}ok${NC}"
fi

# -------------------------------------------------------------- gate (e)
echo "[gate e] no raw os.getenv / os.environ reads outside config layer ..."
E_OUTPUT=$(python tools/ci_env_var_gate.py 2>&1)
E_RC=$?
if [ "$E_RC" -ne 0 ]; then
    echo "${RED}FAIL${NC}: raw env-var reads outside agent/src/config/:"
    echo "$E_OUTPUT"
    FAILED=1
else
    if [ -n "$E_OUTPUT" ]; then
        echo "$E_OUTPUT"
    fi
    echo "${GREEN}ok${NC}"
fi

# -------------------------------------------------------------- gate (f)
# `some_module.os` IS the shared os module, so patching an attribute through it
# reaches every importer in the process. pytest's own teardown calls os.scandir
# and os.replace while fixture finalizers are still pending, so a replacement
# that raises aborts the teardown chain and its undo never runs (#1123 -- one
# such test produced ~3000 cascading errors). Patch the module's REFERENCE
# instead: tests/module_os_helpers.py::patch_module_os.
echo "[gate f] no process-wide os patches in tests ..."
F_OUTPUT=$(grep -rn "setattr([a-zA-Z_][a-zA-Z_0-9]*\.os," agent/tests --include="*.py" \
    | grep -v "^agent/tests/module_os_helpers.py:" || true)
if [ -n "$F_OUTPUT" ]; then
    echo "${RED}FAIL${NC}: patch the module's os reference, not the shared os module:"
    echo "$F_OUTPUT"
    echo "  use: from tests.module_os_helpers import patch_module_os"
    FAILED=1
else
    echo "${GREEN}ok${NC}"
fi

# -------------------------------------------------------------- gate (g)
echo "[gate g] no tracked internal documents ..."
if ! python tools/ci_private_files_gate.py; then
    FAILED=1
fi

# --------------------------------------------------------------- result
if [ "$FAILED" -ne 0 ]; then
    echo
    echo "${RED}ci_grep_gates: one or more gates failed${NC}"
    exit 1
fi

echo
echo "${GREEN}ci_grep_gates: all gates passed${NC}"
exit 0
