#!/usr/bin/env bash
# Prepare only the Lite workers. Existing shared models are read in place.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ ${WSL_DISTRO_NAME:-} == Ubuntu-AI ]]
dest=/srv/ai/services/speech-project-8gb-vox
mkdir -p "$dest"
files=(cpu_translate cpu_separator worker lite_words lite_captions lite_cast lite_evidence
       lite_asr spoken_dialogue spoken_mandarin lite_delivery lite_clarity cosy_worker
       cosy_reference voice_candidates vox_separator opening_priority)
copy_worker() {
    local file=$1 name digest temp
    name=$(basename "$file")
    digest=$(sha256sum "$file" | cut -d' ' -f1)
    if [[ -f "$dest/$name" ]] && cmp -s "$file" "$dest/$name"; then return; fi
    temp=$(mktemp "$dest/.$name.XXXXXX")
    install -m 0644 "$file" "$temp"
    printf '%s  %s\n' "$digest" "$temp" | sha256sum --check --status
    mv -f -- "$temp" "$dest/$name"
}
for name in "${files[@]}"; do copy_worker "experiments/dubbing-8gb/$name.py"; done
copy_worker scripts/youtube_player/scene_separator.py
echo "Lite workers ready in $dest"
