# Stash BooruTagger

A locally hosted web app that pulls images from a [Stash](https://stashapp.cc) instance,
suggests Danbooru-style tags with an AI tagger (like the
[DeepDanbooru Space](https://huggingface.co/spaces/hysts/DeepDanbooru)), lets you confirm
which tags are right, and writes them back to the image in Stash.

## Quick start (Windows)

```powershell
.\run.ps1                # optional: -Port 8080 -HostAddress 0.0.0.0
.\run.ps1 -Gpu           # NVIDIA GPU build (requirements-gpu.txt); -Cpu switches back
```

If PowerShell blocks scripts, run `powershell -ExecutionPolicy Bypass -File run.ps1` instead.
Then open <http://127.0.0.1:7860>. The first run creates `.venv`, installs dependencies,
and the first tagging downloads the model (~380 MB for the default) into `models/`.

Manual setup on any OS:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7860
```

## Configuration

Open **Settings** in the app (saved to `config.json`; see `config.example.json`).
`STASH_URL` / `STASH_API_KEY` environment variables override the file.

| Setting | Meaning |
|---|---|
| Stash URL / API key | API key is under *Settings → Security* in Stash (only needed if Stash has a login). |
| General / character threshold | Confidence at which a suggestion starts out ticked. The slider in the UI adjusts the general threshold for the session. |
| Underscores → spaces, Title Case, Tag prefix | How model tags (`long_hair`) map to Stash tag names. Existing Stash tags are matched case-insensitively by name **and alias**, so you can alias e.g. `Long Hair` to `long_hair`. |
| Create missing tags | Create tags in Stash that don't exist yet; otherwise they are skipped. |
| Suggest characters / Create missing performers | Character tags from the model become **performers**. `rem_(re:zero)` is matched case-insensitively against performer names, aliases and "Name (Disambiguation)"; the series picks between same-named performers. New ones are created as `Rem`, disambiguation `re:zero`, with `rem_(re:zero)` as an alias. |
| Suggest series tags / Parent tag for new series tags | For each detected character the app asks Danbooru which series (copyright) tags are on ≥ 60% of that character's posts (`korra` → *The Legend of Korra*), and suggests them with the character's confidence and threshold. Names are matched to Stash with a leading "The" or a "(series)" suffix dropped, so *Legend of Korra* matches. Lookups are cached in `models/danbooru_series.json`. New series tags can be created under a parent tag such as *Copyright*. Add a series' Danbooru name (e.g. `avatar_legends`) to *Never suggest* to hide it. |
| Marker tag | Tag added to every image you save (e.g. `AI Tagged`), handy for filtering. |
| Never suggest | Model tags to hide (e.g. `simple_background`). |

## Using it

1. Pick a list on the left: *Images with no tags*, *Not organized*, or *All*, plus search/sort.
2. Click an image. The model runs (the next image is pre-tagged in the background).
3. Tick or untick suggestions. Badges show **on image**, **new** (will be created) and
   character/rating tags. Remove existing tags with ×, or add tags by hand (autocompletes from Stash).
4. **Save & next** (`Ctrl+Enter`) replaces the image's tags with what's shown under *On image*.
   `→` skips and `←` goes back.

### Tagging several images at once

Ctrl+click thumbnails to add/remove them, or Shift+click to select a range (Ctrl+Shift+click
adds a range). The selection is shown as tiles and the model runs on every image.

- **Shared suggestions** lists only tags/performers suggested for *every* selected image, ranked by
  their **lowest** confidence across the selection (hover a row to see the highest too).
- Existing tags show how many of the selected images have them (e.g. `Ponytail 2/5`).
- Saving **adds** the ticked items to every selected image and removes only what you removed with ×;
  each image keeps its other tags. A ticked suggestion that some images already have is added to the rest.
- `Esc` drops back to the first image; clicking a tile opens that image on its own.

## Models

| Model | Notes |
|---|---|
| `wd-vit-tagger-v3` (default) | SmilingWolf WD v3, ONNX, fast on CPU |
| `wd-swinv2` / `wd-convnext` / `wd-vit-large` / `wd-eva02-large` | Larger WD v3 variants, more accurate and slower |
| `deepdanbooru` | The model used by the DeepDanbooru Space. Needs TensorFlow: `pip install -r requirements-deepdanbooru.txt` |

GPU (NVIDIA): run `.\run.ps1 -Gpu` once (or manually: `pip uninstall -y onnxruntime` then
`pip install -r requirements-gpu.txt`). This installs
`onnxruntime-gpu` with the CUDA/cuDNN libraries from pip (~1.6 GB, no system CUDA install needed).
`onnxruntime-directml` works for other DirectX 12 GPUs on Windows. The app picks the GPU automatically
and shows the device next to the suggestions (e.g. "GPU (CUDA)"). WD ViT v3 on an RTX 3080 takes
~13 ms per image in batches of 8, versus ~410 ms on CPU.

Predictions are saved in `data/boorutagger.db` (SQLite, ~0.8 KB per image), keyed by model and the
file's MD5, so reopening an image is instant and a replaced file is re-tagged.

Image "clips" (mp4/webm images in Stash) are tagged from their thumbnail.
