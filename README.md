# <img src="static/favicon.svg" alt="" width="36" height="36" align="top"> Stash BooruTagger

A locally hosted web app that uses an AI tagger to suggest Danbooru-style tags for [Stash](https://stashapp.cc) images.
Supports manual workflows and automated batch jobs with options for reviewing tags before they are applied.

This app has primarily been tested with anime-style content, but it should also work well with photo realistic 
content as well.

## Screenshots

**Tagging:** Manually approve AI suggested tags one image at a time
or review the output of an automated batch job. Confidence thresholds can be set to automatically
apply tags where the AI is confident enough about its assessment.

![The tagging page](docs/screenshots/tagging.png)

**Batch Jobs:** Queue jobs to apply the AI tagger to a subset of your Stash images. Finished jobs show how many images were tagged or queued for review, 
why images were queued, and the most common missing and applied tags.

![A batch job](docs/screenshots/batch-job.png)

**Missing Tags:** The Missing Tags page allows the user to quickly review 
tags, series, and performers the model was confident about that aren't in Stash
yet, ranked by how many waiting images each holds up, ready to create, alias, or hide.

![The missing tags page](docs/screenshots/missing-tags.png)

## Requirements

- **Python 3.14** (tested with 3.14.3). Earlier versions back to 3.10 may work but haven't been tested.
- **Stash v0.32** (tested with a v0.32.0 development build). The app talks to Stash's GraphQL API,
  which can change between releases, so older or newer versions may not work fully.
- Windows for the `run.ps1` / `test.ps1` scripts; other systems can use the manual setup below, or
  [Docker](#docker) on any system (tested with Docker Desktop on Windows, engine 27).
- Optional: an NVIDIA GPU for much faster tagging (see [Models](#models)).

## Quick start (Windows)

```powershell
.\run.ps1                # optional: -Port 8080
.\run.ps1 -Gpu           # NVIDIA GPU build (requirements-gpu.txt); -Cpu switches back
```

> **About `-HostAddress`.** `run.ps1` listens on `127.0.0.1` (this computer only) unless you pass
> `-HostAddress`. Setting it to `0.0.0.0` or a network address makes the app reachable by every
> device on your network, with full access to your Stash and no password. Don't, unless you
> trust everything on that network; never expose it to the internet (port forwarding, a reverse
> proxy without its own login, or a tunnel).

If PowerShell blocks scripts, run `powershell -ExecutionPolicy Bypass -File run.ps1` instead.
Then open <http://127.0.0.1:7860>. The first run creates `.venv`, installs dependencies,
and the first tagging downloads the model (~380 MB for the default) into `models/`.

Manual setup on any OS:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7860
```

## Docker

Docker runs the app with everything it needs (Python, ffmpeg, the model runtime) on Windows, macOS
or Linux, NAS systems and Unraid included. You need Docker Desktop (Windows, macOS) or Docker
Engine with the compose plugin (Linux).

**1. Point it at Stash.** Edit `STASH_URL` in `docker-compose.yml`: it's the address the app reaches
Stash at *from inside its container*, which isn't `localhost`:

| Where Stash runs | `STASH_URL` |
|---|---|
| On the same computer, not in Docker | `http://host.docker.internal:9999` (the default) |
| In Docker, in the same compose file | `http://stash:9999` (Stash's service name) |
| In Docker, in another compose project | its container name, e.g. `http://stash:9999`, after joining its network (see the comments in `docker-compose.yml`) |
| On another computer | its address, e.g. `http://192.168.1.20:9999` |

Use your Stash's port if it isn't 9999. Set `STASH_PUBLIC_URL` to the address *your browser* opens
Stash at (e.g. `http://localhost:9999`), so the app's "Stash ↗" links work, and `STASH_API_KEY`
if Stash has a login (or enter the key in the app's Settings instead).

**2. Start it:**

```sh
docker compose up -d --build
```

and open <http://127.0.0.1:7860>. The first build takes a few minutes; the first tagging downloads
the model (~380 MB). `docker compose logs -f` shows the app's output; `docker compose down` stops it.

**NVIDIA GPU:** add the GPU file (a ~3 GB image, with its own CUDA libraries):

```sh
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

It needs the NVIDIA driver on the host, plus the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
on Linux; Docker Desktop on Windows supports it through WSL 2. The tagger shows "GPU (CUDA)" when
it's used. The DeepDanbooru model isn't included in the images (it needs TensorFlow); the WD models are.

**Reaching it from other devices.** `docker-compose.yml` publishes the app on `127.0.0.1` only: this
computer. The same warning as for `-HostAddress` applies before changing `"127.0.0.1:7860:7860"` to
`"7860:7860"`: the app has no login and full access to your Stash. On Linux, ports Docker publishes
bypass `ufw` / `firewalld` rules, so a firewall won't protect it.

**Settings and environment variables.** Settings made in the app are kept in the data volume.
`STASH_URL`, `STASH_API_KEY` and `STASH_PUBLIC_URL` from the compose file win over them: the Settings
page shows those as fixed, and they're never written into `config.json`. The images also turn off
`huggingface_hub`'s usage statistics (`HF_HUB_DISABLE_TELEMETRY=1`).

**Data, permissions and backups.** Two volumes keep everything between restarts and updates:

| Volume | Holds |
|---|---|
| `/data` | `config.json` and `boorutagger.db` (see [The app's own database](#the-apps-own-database)): back this up |
| `/models` | downloaded models, re-downloaded if lost |

The app runs as user and group 1000, not as root; set `PUID` / `PGID` to use another (e.g. `99` /
`100` on Unraid). On start, the container gives both folders to that user, so bind-mounting host
folders (`./data:/data`) and files copied in with `docker cp` work. Don't put `/data` on a network
share (SMB/NFS): the database needs reliable file locking. To back up the data volume:

```sh
docker compose stop
docker run --rm --volumes-from boorutagger -v "${PWD}:/backup" alpine tar czf /backup/boorutagger-data.tgz -C /data .
docker compose start
```

To move an existing install into Docker, copy your `config.json` and `data/boorutagger.db` in (with
the container stopped: `docker cp config.json boorutagger:/data/` and
`docker cp data/boorutagger.db boorutagger:/data/`). If the copied `config.json` has a Stash URL of
`localhost`, `STASH_URL` in the compose file takes over from it.

**Updating:** `git pull`, then `docker compose up -d --build` (add the GPU file if you use it). The
volumes are kept and the database updates itself. Released versions are also published as ready-made
images, `ghcr.io/weedlordvegeta420/stash-boorutagger:latest` (CPU) and `:latest-gpu`: to use one
without building, replace `build: .` in `docker-compose.yml` with
`image: ghcr.io/weedlordvegeta420/stash-boorutagger:latest`.

## Configuration

Open **Settings** in the app (saved to `config.json`; see `config.example.json`).
The `STASH_URL`, `STASH_API_KEY` and `STASH_PUBLIC_URL` environment variables override the file;
the Settings page shows them as fixed, and they're never written into it.

| Setting | Meaning |
|---|---|
| Stash URL / API key | API key is under *Settings → Security* in Stash (only needed if Stash has a login). |
| Stash address for links | Where your browser opens Stash, for the "Stash ↗" links. Only needed when the app reaches Stash at an address your browser can't, as in Docker. Blank: the Stash URL. |
| General / character threshold | Confidence at which a suggestion starts out ticked. The slider in the UI adjusts the general threshold for the session. |
| Underscores → spaces, Title Case, Tag prefix | How model tags (`long_hair`) map to Stash tag names. Existing Stash tags are matched case-insensitively by name **and alias**, so you can alias e.g. `Long Hair` to `long_hair`. |
| Create missing tags | Create tags in Stash that don't exist yet; otherwise they are skipped. |
| Image rating | How the rating above *Save & next* is entered: 5 stars, 10 stars, or a decimal 0.0–10.0. Stash stores ratings as 0–100 (a star is 20 or 10; 7.5 is 75). Click the current star again (or ×) to clear; ↺ undoes the change. The rating is saved with the tags; with several images selected it applies to all, and "mixed" ratings are left alone unless you set one. |
| Danbooru wiki descriptions for new tags | Tags the app creates (from the tagger or a batch job) get the Danbooru wiki summary and a link to the page as their Stash description. Looked up by the model's tag name, so Title Case or a prefix don't matter. The marker and series parent tags are left blank, as are tags with no wiki page. |
| Suggest characters / Create missing performers | Character tags from the model become **performers**. `rem_(re:zero)` is matched case-insensitively against performer names, aliases and "Name (Disambiguation)"; the series picks between same-named performers. New ones are created as `Rem`, disambiguation `re:zero`, with `rem_(re:zero)` as an alias. |
| Suggest series tags / Parent tag for new series tags | For each detected character the app asks Danbooru which series (copyright) tags are on ≥ 60% of that character's posts (`korra` → *The Legend of Korra*), and suggests them with the character's confidence and threshold. Names are matched to Stash with a leading "The" or a "(series)" suffix dropped, so *Legend of Korra* matches. Lookups are saved in the database (refreshed after 90 days; "no series" after 14). New series tags can be created under a parent tag such as *Copyright*. Add a series' Danbooru name (e.g. `avatar_legends`) to *Never suggest* to hide it. |
| Marker tag | Tag added to every image you save (e.g. `AI Tagged`), handy for filtering. |
| Never suggest | Model tags to hide (e.g. `simple_background`). |
| Blur all images | Blurs every image and video on every page (an NSFW filter), e.g. for screenshots for documentation or support. Off by default; tagging works the same. |

## Using it

1. Pick a list on the left: *Images with no tags*, *Not organized*, or *All*, plus search/sort.
   The 📁 button next to the search box (here and on the Batch page) browses Stash's library
   folders; picking one fills the box with the folder's path in quotes (e.g. `"Z:\Pics\Artist\"`),
   which matches the images in that folder and its subfolders.
   The list shows 30, 60 or 100 images a page (chosen next to the pager). Its total is counted
   separately, since counting is the slow half of Stash's query: the images show first, and the
   total follows (kept for a minute and lowered as saved images leave the list). The next page is
   loaded in the background, so moving on to it (from a page's last image, or with ›) is instant.
   A background page loaded within the last minute is used as it is; an older one is shown at once
   and checked with Stash, which updates it if the list changed. Not for *Date updated* order, nor
   for › after saved images left a filtered list (the next page number has shifted then).
   *Random* order keeps the same shuffle from page to page and across visits; 🔀 next to it
   shuffles again.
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

## Batch jobs

**Batch** in the header opens `/batch`, pre-filled with the list you were looking at. A job runs the
model over every matching image in the background (one job at a time; it survives restarts and comes
back paused), going through images in ascending id order so it can resume and isn't thrown off as
images leave the filter.

- **Modes**
  - **Dry run** writes nothing: every image is recorded with what the rules *would* do.
  - **Auto-apply + review queue** writes images that pass the rules and leaves the rest untouched,
    queued for review inside the app (no review tag is added in Stash).
  - **Auto-apply only** writes every image's confident tags and queues nothing.
  Writing only ever *adds* tags/performers (plus the marker tag, also on images with nothing to
  add, so the "without marker tag" filter skips them next time); it never removes anything or
  changes *organized*. Writing modes ask for confirmation first.
- **Undo job** removes exactly the tags/performers the job added to each image (ones already on an
  image are kept) and can also delete the tags/performers it created if nothing uses them any more.
- **Retry failed** re-processes a job's failed images. If Stash refuses 10 writes in a row the job
  pauses (the rest of that page is marked failed): fix Stash, Retry failed, then Resume.
- **Re-check queue** runs the job's rules again on the images still waiting for review, against Stash
  as it is now: tags, aliases and performers you've added since, plus your current *Never suggest*
  list and Tag accuracy rules (the job's thresholds and naming stay as they were). Images that now
  pass are written like the rest of the job (and Undo job covers them); the others stay queued with
  up-to-date reasons, and the job's "why queued" / "missing" lists are recounted over what's still
  waiting. Saved predictions are reused; a file changed since the job is tagged again, and an image
  deleted from Stash leaves the queue. Available on done, paused or cancelled jobs (pause a running
  job first). It can be paused, resumed (also after a restart) or cancelled, which returns the job
  to the status it had.
- **Rules** (frozen with the job): existing tags are applied at ≥ 0.85, existing performers and their
  series at ≥ 0.95, missing tags/performers are created at ≥ the auto-create threshold (default never).
  An image is queued for review when a confident tag (≥ its auto threshold) or a likely performer
  (≥ the character threshold) doesn't exist in Stash, a character is likely but below the auto
  threshold, or it has fewer confident tags than the minimum.
- The job page shows progress, speed and time left, why images were queued, the most common missing
  tags/performers (create or alias them in Stash, blacklist them, or set an auto-create threshold),
  the tags applied most, an activity log, and every image's planned changes. Clicking a result opens
  it in the tagger (`/?image=<id>`).
- Throughput: saved predictions are reused (no download). Fresh images ran at ~20–25 images/s on an
  RTX 3080, limited by Stash downloads and first-time Danbooru series lookups (1 per second, with a
  back-off when Danbooru rate-limits).

### Review queue

Images a job queued are kept in the app (nothing is added to them in Stash). On the tagging page,
pick **Review queue** in the list filter, then *All jobs* (writing jobs that haven't been undone)
or one job (also dry runs); **Review N waiting** on a job's Batch page opens the same list.
Selecting a queued image shows why it was queued, and suggestions the job's rules would have
applied get an **auto** badge. Saving an image (even without changes) takes it out of the queue
of every job; the Batch page marks it *reviewed*. Predictions are saved, so queued images open
without running the model again.

**Re-check** next to the job picker re-checks the queue shown (see *Re-check queue* above): one job,
or *All jobs*, which re-checks every writing job with images waiting. An image waiting in several
jobs is re-checked once, by the newest of them (your latest rules). Jobs that are running, being
undone or retrying failed images are left out and named; pause a running job to include it.

### Missing tags

**Missing tags** (`/missing`, linked from the Batch page) lists the tags, series and performers the
model was confident about that aren't in Stash, which is the main reason images get queued. They're
ranked by how many images still waiting for review need them (each image counted once, across all
jobs or one job), with example images that open in the review queue. For each:

- **Create** adds it to Stash: tags with their Danbooru description, series under the series parent
  tag, characters as performers (with the model's tag as an alias).
- **Alias…** adds it as an alias of an existing tag (by name) or performer (by the model's
  character tag), so it matches that tag/performer from now on.
- **Hide** adds it to *Never suggest* (Unhide takes it back off).

When you handle the last open entry and the list becomes empty, the page offers to re-check the
images waiting for review in the jobs shown (all jobs here includes dry runs), so the ones you
unblocked get tagged without opening each of them.

The list is shown 25, 50 or 100 entries a page (filters are applied before paging), and ticked
entries stay selected across pages, so you can select several to create or hide them at once.
Building the list means reading every waiting image's plan, so the server keeps it for up to a
minute: a running job's new pages or your reviews refresh it once it's 15 seconds old, deleting or
undoing a job refreshes it at once, and create / alias / hide always show immediately. Changes apply to later jobs and to the tagger's
suggestions; images already queued are updated when you **Re-check queue** on their job.

### Tag accuracy (learning from your reviews)

Every save in the tagger records, per image and model, which suggestions you kept, which ticked
ones you unticked, which below-threshold ones you ticked, which existing tags you removed (e.g.
after a batch job applied them) and which tags you added by hand that the model didn't suggest.
Suggestions left unticked below their threshold aren't recorded. Hovering a suggestion shows how
often you kept it.

**Accuracy** (`/accuracy`) shows, per tag, how often you kept it and the confidence ranges where you
kept or dropped it. Once a tag has at least 10 kept-or-dropped saves it recommends one change, which
is only made when you click **Apply**:

- **Never suggest**: dropped at least 80% of the time.
- **Raise its threshold**: to the lowest value at which you kept at least 90% of what passes.
- **Lower its threshold**: you often ticked it below its threshold.
- **Don't auto-apply**: dropped or removed at least 3 times (30%) even at ≥ 0.85 confidence.

Tags you keep adding by hand are listed as model blind spots. A tag's own threshold (per model) is
used to pre-tick it in the tagger and is an extra bar for batch jobs, which auto-apply only at or
above both it and the job's threshold; "no auto-apply" tags are never applied by jobs. Thresholds
can also be set or reset by hand on the page.

When a job writes an image, that image also leaves the review queue of older jobs.

Clips without a generated thumbnail (Stash then serves the video itself) are tagged and shown from a
single frame grabbed with ffmpeg (from PATH, or the ffmpeg Stash is configured with).

## Your data and privacy

Your images never leave your computer: they're read from Stash and tagged locally. The app only
contacts these outside services:

| Service | What is sent | When | Turn it off |
|---|---|---|---|
| Hugging Face (huggingface.co) | Model file requests | Once per model, the first time it's used (then kept in `models/`) | Download once, then work offline |
| Danbooru (danbooru.donmai.us) | Tag names, e.g. `long_hair` | When the app creates a tag, to fetch its wiki description | *Settings → Danbooru wiki descriptions for new tags* |
| Danbooru | Character tag names, e.g. `rem_(re:zero)` | When a character is detected, to find its series | *Settings → Suggest series tags* |

Danbooru answers are saved in the app's database, so each name is only looked up once in a while.
Nothing identifying you or your library (file names, paths, image counts) is sent anywhere. The
`huggingface_hub` library may send anonymous usage statistics on download; set the environment
variable `HF_HUB_DISABLE_TELEMETRY=1` to stop it.

## Back up before batch jobs

A batch job can change thousands of images in Stash in one go. The app keeps an undo log for every
job, but **back up Stash's database before your first large job** (in Stash: *Settings → Tasks →
Backup*), and after changing rules or thresholds you haven't tried on a small job first.

### The app's own database

BooruTagger keeps its own data apart from Stash, in `data/boorutagger.db` (SQLite):

- saved predictions (so reopening an image is instant),
- batch jobs, with their review queues and undo logs,
- what you've accepted and rejected in reviews, which the *Tag accuracy* page learns from,
- the Danbooru series and wiki answers.

Settings, including the Stash API key in plain text, are in `config.json` (in Docker, both are in
the `/data` volume; see [Docker](#docker)). Neither file is shared or
committed to git. To back them up, stop the app and copy `config.json` and the `data/` folder
(including any `boorutagger.db-wal` / `-shm` files next to the database). Deleting `data/` doesn't
touch the tags in Stash, but loses the review queues, the ability to undo past jobs and the
learned thresholds. Downloaded models are in `models/` and can be re-downloaded at any time.

## Models

The models are downloaded from Hugging Face the first time each is used; they aren't part of this
repository and keep their own licenses:

| Model | Source | License |
|---|---|---|
| WD v3 taggers by SmilingWolf | [SmilingWolf on Hugging Face](https://huggingface.co/SmilingWolf) | Apache-2.0 |
| DeepDanbooru (KichangKim) | [public-data/DeepDanbooru](https://huggingface.co/public-data/DeepDanbooru), from [KichangKim/DeepDanbooru](https://github.com/KichangKim/DeepDanbooru) | MIT |

The tag names come from Danbooru, and model predictions can be wrong or offensive: review
before saving, or use a batch job's review queue.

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
The same database keeps batch jobs and the Danbooru series lookups and wiki summaries (wiki
refreshed after 30 days; missing pages re-checked after 7). When Danbooru is unreachable or
rate-limiting, older saved answers are used.

Image "clips" (mp4/webm images in Stash) are tagged from their thumbnail.

## Development Tests

```powershell
.\test.ps1                       # everything (installs pytest into .venv the first time)
.\test.ps1 tests\test_rules.py   # one file; any other pytest options work too, e.g. -k undo, -x, --lf
```

Other OSes: `.venv/bin/pip install -r requirements-dev.txt`, then `.venv/bin/python -m pytest`.

The suite needs no Stash, model download, GPU or network: each test gets its own SQLite database
and config in a temporary folder, Danbooru answers are stubbed, and `tests/conftest.py` provides an
in-memory Stash (the real `StashClient` code runs against it) and a fake model. Batch jobs are run
end to end (write, undo, retry, pause, review queue) synchronously.


### Screenshots

The screenshots above are taken by `tools/screenshots.mjs` (Node 22+, with Chrome or Edge
installed). Run it against a copy of the app with *Blur all images* on; it blurs tag, performer and
file names too, and stops without saving if anything it should blur isn't:

```sh
node tools/screenshots.mjs --url http://127.0.0.1:7860 --job 10   # --job: the batch job to show
```

## Changes

See [CHANGELOG.md](CHANGELOG.md) for what each release added or changed.

## License

[MIT](LICENSE). The models the app downloads have their own licenses (see [Models](#models)).
This project isn't affiliated with Stash, Danbooru, Hugging Face or the model authors.
