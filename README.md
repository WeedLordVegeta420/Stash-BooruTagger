# <img src="static/favicon.svg" alt="" width="36" height="36" align="top"> Stash BooruTagger

[![Tests](https://github.com/WeedLordVegeta420/Stash-BooruTagger/actions/workflows/tests.yml/badge.svg)](https://github.com/WeedLordVegeta420/Stash-BooruTagger/actions/workflows/tests.yml)

A locally hosted web app that uses an AI tagger to suggest Danbooru-style tags for [Stash](https://stashapp.cc) images,
one at a time or in batch jobs, with a review step before anything uncertain is applied. It also has
a Library for browsing and reading your Stash galleries.

It has mostly been tested with anime-style content, but works with photorealistic content too.

## Features

- **Tagging**: approve suggested tags one image at a time, or for several images at once. Tags the
  model is confident about can be ticked for you.
- **Batch jobs**: tag a whole list of images in the background. Confident tags are applied, and
  the rest wait in a review queue. A gallery job copies the tags and performers most of a gallery's
  images share up to the gallery. Every job can be undone.
- **Missing tags**: create, alias or hide the tags, series and performers the model wanted that
  aren't in Stash yet, ranked by how many waiting images each holds up.
- **Accuracy**: learns from what you keep and drop, and recommends per-tag thresholds.
- **Tag details, Tag hierarchy, Duplicates**: fill in descriptions and images from the Danbooru wiki
  and your own library, organize tags under parents from Danbooru's implications and tag groups,
  and merge duplicate tags and performers.
- **Library** (the home page): browse galleries by studio, performer, tag, rating and reading
  status, and read them in the app (one or two pages, manga order, or webtoon). Your place is kept,
  and a Dashboard shows what to continue and how much you read. Browse images on their own too, each
  with a page of its own, and find similar images and galleries by their characters and content.
  Studios, performers and tags each have a list and a page of their own, with your reading of their
  galleries.

## Screenshots

**Tagging:** suggestions for one image, with their confidence, ready to tick and save.

![The tagging page](docs/screenshots/tagging.png)

**Batch jobs:** how many images a job tagged or queued, why, and the most common missing and applied tags.

![A batch job](docs/screenshots/batch-job.png)

**Missing tags:** what the model wanted that isn't in Stash, ready to create, alias or hide.

![The missing tags page](docs/screenshots/missing-tags.png)

**Tag details:** a description from the Danbooru wiki and a picture from your library, previewed as cropped.

![The tag details page](docs/screenshots/tag-details.png)

**Tag hierarchy:** tags placed under parents from Danbooru's implications (Cat Ears under Animal Ears).

![The tag hierarchy page](docs/screenshots/tag-hierarchy.png)

**Library:** your galleries, with your place in each.

![The Library's Galleries tab](docs/screenshots/library.png)

## Requirements

- **Python 3.10 or newer.** Developed on 3.14; the tests also pass on 3.10 and 3.12.
- **Stash v0.32.** The app uses Stash's GraphQL API, which can change between releases, so other
  versions may not work fully.
- Windows for the `run.ps1` / `test.ps1` scripts. Elsewhere, use the manual setup below or
  [Docker](#docker).
- Optional: an NVIDIA GPU for much faster tagging (see [Models](#models)).

## Quick start (Windows)

Install [Git for Windows](https://git-scm.com/download/win) if you don't have it, then:

```powershell
git clone https://github.com/WeedLordVegeta420/Stash-BooruTagger.git
cd Stash-BooruTagger
.\run.ps1                # optional: -Port 8080
.\run.ps1 -Gpu           # NVIDIA GPU build; -Cpu switches back
```

Open <http://127.0.0.1:7860> and enter your Stash address under **⚙ Settings**.

**Updating:** stop the app (`Ctrl+C`) and run `.\run.ps1 -Update` (with your usual options). It
pulls the latest version (or, for a ZIP download, unpacks the latest release over it), installs new
dependencies and starts the app. Your settings, database and models are kept.

## Manual Setup (Any OS)

Clone the repo and then setup the Python environment and launch:
```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7860
```

To update: `git pull`, then the `pip install` line again.

## Docker

Docker runs the app with everything it needs on Windows, macOS, Linux, NAS systems and Unraid. You
only need [`docker-compose.yml`](docker-compose.yml) (plus [`docker-compose.gpu.yml`](docker-compose.gpu.yml)
for an NVIDIA GPU).

**1. Point it at Stash.** Set `STASH_URL` in `docker-compose.yml` to the address the app reaches
Stash at *from inside its container* (not `localhost`):

| Where Stash runs | `STASH_URL` |
|---|---|
| On the same computer, not in Docker | `http://host.docker.internal:9999` (the default) |
| In Docker, in the same compose file | `http://stash:9999` (Stash's service name) |
| In Docker, in another compose project | its container name, after joining its network (see the comments in the file) |
| On another computer | its address, e.g. `http://192.168.1.20:9999` |

Also set `STASH_PUBLIC_URL` to where *your browser* opens Stash (for the "Stash ↗" links), and
`STASH_API_KEY` if Stash has a login. These three win over the app's Settings.

**2. Start it** with `docker compose up -d` and open <http://127.0.0.1:7860>. The first start
downloads the image (~800 MB). `docker compose logs -f` shows the output; `docker compose down` stops it.

**NVIDIA GPU:** `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d` (a ~3 GB image).
It needs the NVIDIA driver, plus the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
on Linux; Docker Desktop on Windows supports it through WSL 2.

**Other devices:** the app is published on `127.0.0.1` only. Changing `"127.0.0.1:7860:7860"` to
`"7860:7860"` opens it to your network, with the same warning as above; on Linux, ports Docker
publishes bypass `ufw` / `firewalld`.

**Data:** the `/data` volume holds `config.json` and the database (back it up); `/models` holds the
downloaded models. The app runs as user 1000 (set `PUID` / `PGID`, e.g. `99` / `100` on Unraid).
Don't put `/data` on a network share: the database needs reliable file locking. To back it up:

```sh
docker compose stop
docker run --rm --volumes-from boorutagger -v "${PWD}:/backup" alpine tar czf /backup/boorutagger-data.tgz -C /data .
docker compose start
```

To move an existing install in, stop the container and `docker cp` your `config.json` and
`data/boorutagger.db` into `boorutagger:/data/`.

**Updating:** `docker compose pull`, then `docker compose up -d` (with the `-f` files for the GPU
image). To stay on one version, use a tag such as `:0.9.0` (or `:0.9.0-gpu`) instead of `:latest`.
To build the image yourself, swap the `image:` line for the `build:` line and use `docker compose up -d --build`.

## Configuration

**⚙ Settings** (saved to `config.json`; see `config.example.json`) holds the Stash connection, the
tagging thresholds and tag naming, and the Library and reader defaults. **Save** checks the
connection to Stash again. The `STASH_URL`, `STASH_API_KEY` and `STASH_PUBLIC_URL` environment
variables override the file, and are never written into it.

Stash tags are matched to the model's tags by name **and alias**, ignoring case, so you can alias
e.g. `Long Hair` to `long_hair`. Character tags become performers, matched the same way.

## Troubleshooting

The status next to the title shows *Not connected* when the app can't reach Stash; hover over it to see why.

- **"Cannot reach Stash at …"**: check the Stash URL (and port) in Settings, and that Stash is
  running. In Docker, see [Docker](#docker): `localhost` is the container itself.
- **"Stash rejected the request: check the API key."**: copy the key from *Settings → Security* in
  Stash into the app's Settings (or `STASH_API_KEY`).
- **"Address already in use"**: another program has port 7860. Use `.\run.ps1 -Port 7861` (in
  Docker, change the first number in `ports`).
- **Tagging fails on first use**: the model is downloading from Hugging Face; check your internet
  connection and try again.
- **Suggestions say "CPU" on an NVIDIA GPU**: run `.\run.ps1 -Gpu` once (in Docker, add the GPU
  file). If it still says CPU, update the NVIDIA driver.
- **"ffmpeg was not found"**: install ffmpeg on `PATH`, or let Stash generate thumbnails for its
  clips. The Docker images include it.
- **No series suggestions or tag descriptions**: they come from Danbooru; when it's unreachable,
  saved answers are used and tagging still works.

## Your data and privacy

Your images never leave your computer: they're read from Stash and tagged locally. The app only
contacts:

| Service | What is sent | When | Turn it off |
|---|---|---|---|
| Hugging Face | Model file requests | The first time each model is used | Download once, then work offline |
| Danbooru | Tag names, e.g. `long_hair` | When a tag is created, for its wiki description | *Settings → Danbooru wiki descriptions* |
| Danbooru | Character names, e.g. `rem_(re:zero)` | When a character is detected, to find its series | *Settings → Suggest series tags* |

Nothing about you or your library (file names, paths, counts) is sent. Danbooru answers are saved,
so each name is looked up only now and then. Set `HF_HUB_DISABLE_TELEMETRY=1` to stop
`huggingface_hub`'s anonymous usage statistics (the Docker images do).

**Back up Stash's database before your first large batch job** (in Stash: *Settings → Tasks →
Backup*). Jobs can be undone, but they can change thousands of images at once.

Tags, performers, ratings, favorites and *Organized* are saved in Stash. The app's own data is in
`data/boorutagger.db` (SQLite): saved predictions, batch jobs with their review queues and undo
logs, what you've kept and dropped, Danbooru answers, and your reading (where you are in each
gallery, when you finished it, and each sitting's pages and time; incognito reading isn't kept).
Settings, including the Stash API key in plain text, are in `config.json`. Neither is shared or
committed. To back them up, stop the app and copy `config.json` and the `data/` folder (with any
`-wal` / `-shm` files). Losing `data/` doesn't touch your tags in Stash, but loses the review
queues, job undo, learned thresholds and reading history. Models in `models/` can be re-downloaded.

## Models

Downloaded from Hugging Face the first time each is used; they keep their own licenses.

| Model | Notes | License |
|---|---|---|
| `wd-vit-tagger-v3` (default) | [SmilingWolf](https://huggingface.co/SmilingWolf) WD v3, ONNX, fast on CPU | Apache-2.0 |
| `wd-swinv2-tagger-v3` | A little more accurate than ViT at about the same speed | Apache-2.0 |
| `wd-eva02-large-tagger-v3` | [SmilingWolf](https://huggingface.co/SmilingWolf)'s largest WD v3: more accurate, slower; its scores run higher (balance point 0.53) | Apache-2.0 |
| `wd-eva02-tagger-2026-canary` | [ashen-sensored](https://huggingface.co/ashen-sensored/wd-eva02-tagger-2026-canary)'s retraining of WD EVA02 Large v3 on Danbooru up to May 2026 (16,473 tags, about 6,000 of them new), in the [ONNX conversion by Misaka41Z](https://huggingface.co/Misaka41Z/wd-eva02-tagger-2026-canary-onnx-v2) (a fixed revision, checked against the original). Its scores run higher: about 0.56 matches 0.35 on WD ViT (Settings suggests the values for each model) | Apache-2.0 |
| `camie-tagger-v2` | [Camais03/camie-tagger-v2](https://huggingface.co/Camais03/camie-tagger-v2), ONNX: 70,527 Danbooru tags, series included (as tags); its artist, year and meta tags are left out | GPL-3.0 |
| `danbooru-tag-query-l16` / `-b16` | [realphongha/danbooru-tag-query](https://huggingface.co/realphongha/danbooru-tag-query) (a fixed revision): DINOv3 with a tag query head, 11,424 tags with series (as tags) but no ratings. L/16 (1.3 GB) scores above WD EVA02 Large in its author's tests; B/16 (390 MB) is WD ViT's size, and slightly ahead of WD SwinV2 in the same tests | [DINOv3 License](https://ai.meta.com/resources/models-and-libraries/dinov3-license/) |
| `pixai-tagger-v1` | [pixai-labs/pixai-tagger-v1.0](https://huggingface.co/pixai-labs/pixai-tagger-v1.0): 30,877 Danbooru tags (8,308 characters) up to May 2026, at 1008 x 1008, in the [ONNX conversion by Mexes](https://huggingface.co/Mexes/pixai-tagger-v1.0-onnx-fp32-fp16-int8) (a fixed revision, checked against the original). The slowest (about 7 images a second on an RTX 3080, 2.4 GB of GPU memory) and the most characters recognised; series as tags; its artist-style and meta tags are left out | Apache-2.0 |

Tag names come from Danbooru, and predictions can be wrong or offensive: review before saving, or
use a batch job's review queue.

**GPU:** `.\run.ps1 -Gpu` installs `onnxruntime-gpu` with its CUDA libraries from pip (~1.6 GB, no
system CUDA needed); by hand: `pip uninstall -y onnxruntime`, then `pip install -r requirements-gpu.txt`.
`onnxruntime-directml` works for other DirectX 12 GPUs on Windows. On an RTX 3080, WD ViT v3 takes
~13 ms per image (~410 ms on CPU), and batch jobs run at about 20–25 images a second.

## Development

```powershell
.\test.ps1                       # all tests (installs pytest into .venv the first time)
.\test.ps1 tests\test_rules.py   # one file; other pytest options work too (-k, -x, --lf)
```

Other systems: `.venv/bin/pip install -r requirements-dev.txt`, then `.venv/bin/python -m pytest`.
The tests need no Stash, model, GPU or network: `tests/conftest.py` provides an in-memory Stash and a
fake model. GitHub runs them on every push (`.github/workflows/tests.yml`).

The screenshots are taken by `tools/screenshots.mjs` (Node 22+, with Chrome or Edge). Run it against
a copy of the app with *Blur all images* on; it blurs names and paths too, and stops without saving
if anything isn't blurred:

```sh
node tools/screenshots.mjs --url http://127.0.0.1:7860 --job 10   # --job: the batch job to show
node tools/screenshots.mjs --url http://127.0.0.1:7860 --only library.png   # just some of them
```

The in-app help is `static/help.html`: one section per page.

## Changes

See [CHANGELOG.md](CHANGELOG.md) for what each release added or changed.

## License

[MIT](LICENSE). The models have their own licenses (see [Models](#models)). This project isn't
affiliated with Stash, Danbooru, Hugging Face or the model authors.
