"""Worker CLI (run with data\venv python):  python -m photovault.ai.worker index [--limit N] [--cpu]"""
import argparse
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="photovault.ai.worker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ix = sub.add_parser("index")
    ix.add_argument("--limit", type=int)
    ix.add_argument("--sample-every", type=int, help="process every Nth new photo (for testing)")
    ix.add_argument("--no-faces", action="store_true")
    ix.add_argument("--cpu", action="store_true")
    ix.add_argument("--workers", type=int, default=4)
    sub.add_parser("sides", help="find out which known faces are seen from the side and take them out of the groups")
    sub.add_parser("retag", help="re-score auto 'thing' tags for all indexed photos")
    f = sub.add_parser("face", help="look at a face marked by hand: where it is, as parts of the upright picture")
    f.add_argument("path")
    f.add_argument("at", type=float, nargs=4)
    a = ap.parse_args(argv)
    if a.cmd == "face":
        import base64
        import json

        from . import byhand
        from .models import Faces
        vec, side = byhand.look(Faces(False), byhand.picture(a.path), a.at)
        print(json.dumps({"vec": vec and base64.b64encode(vec).decode(), "side": side}))
        return
    if a.cmd == "retag":
        from . import autotag, store
        from .models import SigLIP
        print(autotag.retag_all(store.connect(), SigLIP(False).encode_text), "tags written")
        return
    if a.cmd == "sides":
        from . import sides, store
        print(sides.fill(store.connect(), tell=lambda n, of: print(f"{n} of {of}", flush=True)), "faces looked at")
        return
    if a.cmd == "index":
        from . import indexer
        indexer.run(limit=a.limit, use_faces=not a.no_faces, prefer_gpu=not a.cpu, workers=a.workers,
                    sample_every=a.sample_every)


if __name__ == "__main__":
    sys.exit(main())
