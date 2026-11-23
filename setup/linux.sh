#!/usr/bin/env bash
# Run in Ubuntu-AI after installing Python 3.11, uv, git, FFmpeg and libsndfile.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${WSL_DISTRO_NAME:?Run inside the Ubuntu-AI WSL distribution}"
[[ "$WSL_DISTRO_NAME" == Ubuntu-AI ]] || { echo "Expected WSL distribution Ubuntu-AI" >&2; exit 1; }
base=/srv/ai
mkdir -p "$base"/{config,models,venvs,services/speech-sources,cache}
touch "$base/config/gpu.lock"
mirror=${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}

checkout() {
    local dest=$1 url=$2 revision=$3
    if [[ ! -e "$dest" ]]; then
        GIT_LFS_SKIP_SMUDGE=1 git clone --no-checkout "$url" "$dest"
        GIT_LFS_SKIP_SMUDGE=1 git -C "$dest" checkout --detach "$revision"
    else
        [[ "$(git -C "$dest" rev-parse HEAD)" == "$revision" ]] || {
            echo "Check existing SDK at $dest. Expected $revision" >&2; return 1; }
    fi
}
checkout "$base/services/indextts25"     https://modelscope.cn/studios/IndexTeam/IndexTTS-2.5.git     0901e5851e38f79992a805005f9ff80efec17430
checkout "$base/services/speech-sources/fireredtts3-official"     https://github.com/FireRedTeam/FireRedTTS3.git     7a1f3a7282ff184cc1c7f070556baaf5f08b5216

for name in speech-tts28 speech-transformers5 speech-asr speech-preprocess; do
    dest="$base/venvs/$name"
    lock="setup/requirements/$name.txt"
    if [[ ! -e "$dest" ]]; then
        uv venv --python python3.11 "$dest"
    fi
    # Refuse to replace an existing pinned package in a shared environment.
    "$dest/bin/python" - "$lock" <<'PY'
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import sys
for line in Path(sys.argv[1]).read_text().splitlines():
    name, expected = line.split("==", 1)
    try:
        current = version(name)
    except PackageNotFoundError:
        continue
    if current != expected:
        raise SystemExit(f"{name}: existing {current}, release requires {expected}. Inspect this environment.")
PY
    uv pip install --python "$dest/bin/python" --default-index "$mirror" -r "$lock"
done
echo "SDKs and environments ready. Fetch or verify the model files next."
