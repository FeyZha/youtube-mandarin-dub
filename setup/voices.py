"""Prepare the public demo references on the user's machine using the CPU."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "fireredaudio-official": ("FireRedTeam/FireRedAudio", "4bf612ee3d97fc7ea82be9fddd4fb87771732ea9"),
    "ming-tts-official": ("inclusionAI/Ming-3.0-tts", "a39b80660bdc5a4394d5e1d41af6dbfd9c443a54"),
    "mimo-audio-official": ("XiaomiMiMo/MiMo-Audio", "3b3562e9a97f5c222b76c004f435faab51d1daaf"),
}
ANCHORS = {
    "m": "6f784cd5ab8c5dcd5d7a0f676e34657a6866ebfa330ae77f9409e0c094bf2e1c",
    "w": "e101250f5a9489f902daac9050fea8567e5f92950c034ded6e60088531cf1fdf",
}


def obtain(relative, digest, dest, local_root):
    if dest.is_file():
        if hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
            return
        raise ValueError(f"Existing reference differs: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    parts = Path(relative).parts
    repo, rev = SOURCES[parts[1]]
    url = f"https://raw.githubusercontent.com/{repo}/{rev}/" + "/".join(parts[2:])
    source = (local_root / relative).open("rb") if local_root else urlopen(url, timeout=45)
    with source, tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            shutil.copyfileobj(source, out)
            out.close()
            if hashlib.sha256(tmp.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Reference checksum mismatch: {relative}")
            try:
                dest.hardlink_to(tmp)
            except FileExistsError:
                if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                    raise
        finally:
            out.close()
            tmp.unlink(missing_ok=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-root", type=Path, help="reuse local upstream checkouts under DIR/sources")
    args = p.parse_args()
    sys.path.insert(0, str(ROOT / "scripts/youtube_player"))
    from narrator import EXTRA
    from voice_check import embedding
    import soundfile as sf
    import torch
    torch.set_num_threads(3)

    def vector(file):
        pcm, rate = sf.read(file, dtype="float32", always_2d=True)
        return embedding(pcm.mean(axis=1), rate).tolist()

    folder = ROOT / "voice-templates/knowledge-zh-v1"
    rows = []
    for item in json.loads(Path(__file__).with_name("voice-sources.json").read_text("utf8")):
        dest = folder / (item["id"] + ".wav")
        obtain(item["path"], item["sha256"], dest, args.source_root)
        rows.append({k: item[k] for k in ("id", "sha256", "reference_text")} |
                    {"embedding": vector(dest), "pitch": {"median_hz": item["median_hz"]}})
    for key in ("zh-mimo-w", "zh-mimo-m"):
        rel, _, digest = EXTRA[key]
        obtain(rel, digest, ROOT / rel, args.source_root)
    regs = {}
    for code, digest in ANCHORS.items():
        rel = f"sources/mimo-audio-official/examples/prompt_speech_en_{code}.wav"
        dest = ROOT / rel
        obtain(rel, digest, dest, args.source_root)
        regs[code] = {"embedding": vector(dest), "sha256": digest}
    for file, data in [(folder / "bank.json", {"version": 1, "templates": rows}),
                       (ROOT / "voice-templates/scene-zh/registers.json", regs)]:
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=file.parent, delete=False) as out:
            json.dump(data, out, ensure_ascii=False)
        Path(out.name).replace(file)
    print("Mandarin references ready.")


if __name__ == "__main__":
    main()
