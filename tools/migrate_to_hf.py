#!/usr/bin/env python3
"""Migrate and sync the full Sign Language Mocap Archive to a Hugging Face dataset.

Designed for when the GitHub repository approaches its 98 GB target (ahead of
GitHub's 100 GB hard limit). Everything is non-destructive and resumable:

    # 1. Inspect local archive size and compare with Hugging Face (no uploads):
    python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --plan

    # 2. Test sync on a single section first:
    python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --sync --only "SG ASL Dictionary/ASL G"

    # 3. Sync the full archive (resumable, section by section):
    python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --sync

    # 4. Verify 100% file parity before changing GitHub storage:
    python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --verify

    # 5. Ongoing uploads after migration (upload one or more new motion folders):
    python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive \\
        --upload-motion "SG ASL Dictionary/ASL G/SG ASL Gaffe 2026-11-27 Upload"

Needs: `pip install huggingface_hub` and a write token in the HF_TOKEN
environment variable (or an existing `huggingface-cli login` session).
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
from pathlib import Path

ARCHIVE_ROOTS = (
    "SG ASL Dictionary",
    "SG ASL Fingerspelling",
    "Raw Mocap",
    "Rigs",
)
IGNORE_PATTERNS = ["*.blend1", "*.blend2", "**/.DS_Store", "**/Thumbs.db", "**/*.tmp"]
IGNORE_SUFFIXES = (".blend1", ".blend2", ".tmp")
IGNORE_NAMES = (".DS_Store", "Thumbs.db")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def fmt_bytes(n: int) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.2f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.1f} MB"
    return f"{n / 1e3:.1f} KB"


def should_skip(path: Path) -> bool:
    name = path.name
    return name in IGNORE_NAMES or name.lower().endswith(IGNORE_SUFFIXES)


def collect_local_files(root: Path, only: list[str] | None = None) -> dict[str, int]:
    """Return {posix_rel_path: byte_size} for all archive files under ARCHIVE_ROOTS."""
    prefixes = tuple(p.strip("/\\").replace("\\", "/") for p in (only or []))
    found: dict[str, int] = {}
    for top in ARCHIVE_ROOTS:
        base = root / top
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if should_skip(fp):
                    continue
                rel = fp.relative_to(root).as_posix()
                if prefixes and not any(rel == p or rel.startswith(p + "/") for p in prefixes):
                    continue
                found[rel] = fp.stat().st_size
    return found


def section_key(rel: str) -> str:
    parts = rel.split("/")
    if parts[0] in ("SG ASL Dictionary", "SG ASL Fingerspelling") and len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def get_remote_files(hf_repo: str, token: str | None) -> set[str] | None:
    try:
        from huggingface_hub import HfApi
    except ImportError:
        return None
    api = HfApi(token=token)
    try:
        return set(api.list_repo_files(hf_repo, repo_type="dataset"))
    except Exception as e:
        print(f"Note: could not list remote files on {hf_repo} ({e}); showing local inventory only.")
        return None


def cmd_plan(root: Path, hf_repo: str, token: str | None, only: list[str] | None) -> int:
    local = collect_local_files(root, only)
    remote = get_remote_files(hf_repo, token) if hf_repo else None

    by_sec_local: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for rel, sz in local.items():
        by_sec_local[section_key(rel)].append((rel, sz))

    total_files = len(local)
    total_bytes = sum(local.values())
    missing_files = 0
    missing_bytes = 0

    print(f"Archive root: {root}")
    if hf_repo:
        print(f"Hugging Face dataset: {hf_repo}")
    print()
    print(f"{'Section':<36} {'Files':>8} {'Local Size':>12}" + (f" {'To Upload':>12}" if remote is not None else ""))
    print("-" * (72 if remote is not None else 58))
    for sec in sorted(by_sec_local):
        items = by_sec_local[sec]
        sec_bytes = sum(sz for _, sz in items)
        line = f"{sec:<36} {len(items):>8,} {fmt_bytes(sec_bytes):>12}"
        if remote is not None:
            miss = [sz for rel, sz in items if rel not in remote]
            missing_files += len(miss)
            missing_bytes += sum(miss)
            line += f" {fmt_bytes(sum(miss)):>12}"
        print(line)
    print("-" * (72 if remote is not None else 58))
    tail = f" {fmt_bytes(missing_bytes):>12}" if remote is not None else ""
    print(f"{'TOTAL':<36} {total_files:>8,} {fmt_bytes(total_bytes):>12}{tail}")
    if remote is not None:
        print(f"\nAlready on Hugging Face: {total_files - missing_files:,} files | "
              f"Remaining: {missing_files:,} files ({fmt_bytes(missing_bytes)})")
    return 0


def cmd_verify(root: Path, hf_repo: str, token: str | None, only: list[str] | None) -> int:
    if not hf_repo:
        sys.exit("--hf-repo is required for --verify")
    local = collect_local_files(root, only)
    remote = get_remote_files(hf_repo, token)
    if remote is None:
        sys.exit("Could not query Hugging Face (install huggingface_hub and check network/HF_TOKEN).")
    missing = sorted(rel for rel in local if rel not in remote)
    if not missing:
        print(f"VERIFIED: all {len(local):,} local archive files ({fmt_bytes(sum(local.values()))}) "
              f"exist on {hf_repo}.")
        return 0
    miss_bytes = sum(local[rel] for rel in missing)
    print(f"MISSING {len(missing):,} of {len(local):,} files ({fmt_bytes(miss_bytes)}) on {hf_repo}:")
    for rel in missing[:25]:
        print(f"  {rel}")
    if len(missing) > 25:
        print(f"  ... and {len(missing) - 25:,} more")
    return 1


def cmd_sync(root: Path, hf_repo: str, token: str | None, only: list[str] | None,
             dry_run: bool, workers: int) -> int:
    if not hf_repo:
        sys.exit("--hf-repo is required for --sync")
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    if not dry_run:
        api.create_repo(hf_repo, repo_type="dataset", exist_ok=True)
    remote = set(api.list_repo_files(hf_repo, repo_type="dataset")) if not dry_run else (get_remote_files(hf_repo, token) or set())

    local = collect_local_files(root, only)
    by_sec: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for rel, sz in local.items():
        if rel not in remote:
            by_sec[section_key(rel)].append((rel, sz))

    if not by_sec:
        print(f"Everything is already synced to {hf_repo}.")
        return 0

    for sec in sorted(by_sec):
        items = by_sec[sec]
        sec_bytes = sum(sz for _, sz in items)
        sec_path = root / sec
        print(f"\n[{sec}] {len(items):,} new file(s) ({fmt_bytes(sec_bytes)})")
        if dry_run:
            continue
        if hasattr(api, "upload_large_folder") and sec_bytes >= 500_000_000:
            # Prefer HF's resumable multi-commit uploader for large sections (>= 500 MB).
            api.upload_large_folder(
                repo_id=hf_repo,
                repo_type="dataset",
                folder_path=str(root),
                allow_patterns=[f"{sec}/**"],
                ignore_patterns=IGNORE_PATTERNS,
                num_workers=workers,
            )
        else:
            api.upload_folder(
                repo_id=hf_repo,
                repo_type="dataset",
                folder_path=str(sec_path),
                path_in_repo=sec,
                ignore_patterns=IGNORE_PATTERNS,
                commit_message=f"Sync {sec} ({len(items)} files)",
            )
    print("\nSync finished." + (" (dry run)" if dry_run else f" Run --verify to confirm parity on {hf_repo}."))
    return 0


def cmd_upload_motions(root: Path, hf_repo: str, token: str | None, folders: list[str], dry_run: bool) -> int:
    if not hf_repo:
        sys.exit("--hf-repo is required for --upload-motion")
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    if not dry_run:
        api.create_repo(hf_repo, repo_type="dataset", exist_ok=True)

    for raw_folder in folders:
        p = Path(raw_folder)
        if not p.is_absolute():
            p = (root / p).resolve()
        if not p.is_dir():
            sys.exit(f"Motion folder not found: {raw_folder}")
        try:
            rel = p.relative_to(root.resolve()).as_posix()
        except ValueError:
            sys.exit(f"Motion folder must be inside the archive root ({root}): {p}")
        files = [f for f in p.rglob("*") if f.is_file() and not should_skip(f)]
        total = sum(f.stat().st_size for f in files)
        print(f"Uploading {rel} ({len(files)} files, {fmt_bytes(total)}) -> {hf_repo}")
        if not dry_run:
            api.upload_folder(
                repo_id=hf_repo,
                repo_type="dataset",
                folder_path=str(p),
                path_in_repo=rel,
                ignore_patterns=IGNORE_PATTERNS,
                commit_message=f"Add motion {p.name}",
            )
    print("Done." + (" (dry run)" if dry_run else ""))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hf-repo", default=os.environ.get("HF_REPO", ""),
                    help="Hugging Face dataset repo, e.g. StudioGaltMocap/sign-language-mocap-archive")
    ap.add_argument("--root", default="", help="archive root directory (default: this repository)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="show local inventory and remaining upload size")
    mode.add_argument("--sync", action="store_true", help="resumable section-by-section upload to Hugging Face")
    mode.add_argument("--verify", action="store_true", help="verify every local archive file exists on Hugging Face")
    mode.add_argument("--upload-motion", nargs="+", metavar="FOLDER",
                      help="upload one or more motion folders directly to Hugging Face")
    ap.add_argument("--only", nargs="*", help="limit --plan/--sync/--verify to specific prefixes, e.g. 'SG ASL Dictionary/ASL G'")
    ap.add_argument("--dry-run", action="store_true", help="print what would be uploaded without writing to Hugging Face")
    ap.add_argument("--workers", type=int, default=4, help="parallel upload workers for large sections (default: 4)")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else repo_root()
    token = os.environ.get("HF_TOKEN") or None

    if args.plan:
        return cmd_plan(root, args.hf_repo, token, args.only)
    if args.verify:
        return cmd_verify(root, args.hf_repo, token, args.only)
    if args.sync:
        return cmd_sync(root, args.hf_repo, token, args.only, args.dry_run, args.workers)
    return cmd_upload_motions(root, args.hf_repo, token, args.upload_motion, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
