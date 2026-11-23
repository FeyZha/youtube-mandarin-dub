"""Fetch the pinned files from ModelScope, or verify an existing installation."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from uuid import uuid4

CATALOG = json.loads(Path(__file__).with_name("models.json").read_text("utf-8"))


class ModelScopeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or not (target.hostname == "modelscope.cn" or
                                             (target.hostname or "").endswith(".modelscope.cn")):
            raise ValueError(f"Unexpected model mirror: {target.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def matches(path, entry):
    if not path.is_file() or path.stat().st_size != entry["bytes"]:
        return False
    digest = sha256()
    with path.open("rb") as source:
        while chunk := source.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest() == entry["sha256"]


def fetch(path, entry):
    if path.exists():
        raise ValueError(f"Existing file differs. Inspect it before retrying: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + "." + uuid4().hex + ".part")
    query = urlencode({"Revision": entry["revision"], "FilePath": entry["file"]})
    url = f"https://modelscope.cn/api/v1/models/{entry['repo']}/repo?{query}"
    try:
        with build_opener(ModelScopeRedirect()).open(Request(url), timeout=90) as stream, partial.open("xb") as out:
            shutil.copyfileobj(stream, out, length=1024 * 1024)
        if not matches(partial, entry):
            raise ValueError(f"SHA256 or size mismatch: {entry['path']}")
        # Publish a complete file without overwriting another installer's work.
        try:
            path.hardlink_to(partial)
        except FileExistsError:
            if not matches(path, entry):
                raise
    finally:
        partial.unlink(missing_ok=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("list", "fetch", "verify"), default="list", nargs="?")
    p.add_argument("--root", type=Path, default=Path("/srv/ai/models"))
    args = p.parse_args()
    if args.action == "list":
        for item in CATALOG:
            print(f"{item['bytes'] / 2**20:9.1f} MiB  {item['path']}")
        print(f"Total: {sum(item['bytes'] for item in CATALOG) / 2**30:.2f} GiB")
        return
    invalid = []
    for item in CATALOG:
        path = args.root / item["path"]
        if matches(path, item):
            print("OK", item["path"], flush=True)
        elif args.action == "verify":
            invalid.append(str(path))
        else:
            print("Fetching", item["path"], flush=True)
            fetch(path, item)
    config = args.root / "demucs-htdemucs/htdemucs.yaml"
    if args.action == "fetch" and not config.exists():
        with config.open("x", encoding="ascii") as f:
            f.write("models: ['955717e8']\n")
    if not config.exists() or "955717e8" not in config.read_text("utf8"):
        invalid.append(str(config))
    if invalid:
        raise SystemExit("Missing or different files:\n" + "\n".join(invalid))


if __name__ == "__main__":
    main()
