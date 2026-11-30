# Full-Archive Hugging Face Migration Runbook

GitHub enforces a **100 GB** repository storage limit. The `Update catalog` workflow monitors exact GitHub repo size on every push and alerts at **85 GB**, **90 GB**, and **95 GB** ahead of Studio Galt's **98 GB** migration target.

When it is time to migrate, Hugging Face Datasets (Xet-backed storage) becomes the canonical home for all heavy media and mocap files (`SG ASL Dictionary/`, `SG ASL Fingerspelling/`, `Raw Mocap/`, `Rigs/`, and `packs/`), while GitHub stays as the lightweight hub (< 50 MB) for `catalog/`, `tools/`, `site/` (GitHub Pages gallery), `Documentation/`, Issues/Discussions, and Zenodo citations.

---

## Prerequisites

```bash
pip install -U huggingface_hub
```

Set a Hugging Face access token with **write** permission:

```powershell
$env:HF_TOKEN = "hf_..."
$env:HF_REPO  = "StudioGaltMocap/sign-language-mocap-archive"
```

---

## Step 1 — Plan & dry-run (at ~85–90 GB)

Inspect every section's size and see what is not yet on Hugging Face:

```bash
python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --plan
```

Test on a single letter first:

```bash
python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --sync --only "SG ASL Dictionary/ASL G"
```

---

## Step 2 — Full resumable sync (at ~90–95 GB)

Upload all sections (`SG ASL Dictionary`, `SG ASL Fingerspelling`, `Raw Mocap`, `Rigs`). Sections >= 500 MB automatically use Hugging Face's multi-threaded resumable `upload_large_folder`:

```bash
python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --sync
```

If interrupted, re-run the exact same command — files already on Hugging Face are skipped automatically.

---

## Step 3 — Verify 100% file parity

Before changing any gallery URLs or pruning heavy binaries from GitHub, verify every single local file is present on Hugging Face:

```bash
python tools/migrate_to_hf.py --hf-repo StudioGaltMocap/sign-language-mocap-archive --verify
```

Do not proceed until this exits with code `0` (`VERIFIED: all ... local archive files exist`).

---

## Step 4 — Switch the gallery to stream from Hugging Face

In `.github/workflows/pages.yml`, add `--hf-repo "${{ vars.HF_REPO }}"` to the `Build gallery` step:

```yaml
python tools/build_site.py \
  --repo "${{ github.repository }}" \
  --branch "${{ github.event.repository.default_branch || 'main' }}" \
  --release latest \
  --hf-repo "${{ vars.HF_REPO }}"
```

When `--hf-repo` is set:
- Preview videos, GIFs, and individual file downloads stream directly from `https://huggingface.co/datasets/<HF_REPO>/resolve/main/...`.
- Sign pages link to Hugging Face folders and provide a one-click `huggingface-cli download` command instead of GitHub sparse-checkout.

---

## Step 5 — Ongoing uploads after migration

Upload new motion folders directly to Hugging Face:

```bash
python tools/migrate_to_hf.py \
  --hf-repo StudioGaltMocap/sign-language-mocap-archive \
  --upload-motion "SG ASL Dictionary/ASL H/SG ASL Hello 2027-1-15 Upload"
```

Then commit only the lightweight metadata (`ReadMe.txt`, `ShapeKeys.txt`, `Framelog.txt`) or updated `catalog/` to GitHub so `Update catalog`, `Publish gallery`, and `Monthly release` keep running identically with GitHub well under 1 GB.
