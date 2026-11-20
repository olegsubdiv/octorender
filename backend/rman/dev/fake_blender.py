"""Имитация вывода blender -b для тестов и демо-режима.

Запуск: python fake_blender.py --frames 1 5 --outdir C:/tmp/out [--fail-at 3] [--delay 0.01]
"""
import argparse
import sys
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", nargs=2, type=int, required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--fail-at", type=int, default=None)
    ap.add_argument("--delay", type=float, default=0.01)
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    start, end = args.frames
    print("Blender 4.4.3 (fake)", flush=True)
    for frame in range(start, end + 1):
        print(f"Fra:{frame} Mem:100.00M | Syncing scene", flush=True)
        if args.fail_at == frame:
            print("Error: simulated failure", flush=True)
            return 1
        for sample in (16, 32, 64):
            print(f"Fra:{frame} Mem:100.00M | Scene, ViewLayer | Sample {sample}/64",
                  flush=True)
            time.sleep(args.delay)
        out = outdir / f"fake_{frame:04d}.png"
        out.write_bytes(b"PNG")
        print(f"Saved: '{out}'", flush=True)
    print("Blender quit", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
