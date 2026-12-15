# Changelog

All notable changes to Stash BooruTagger are listed here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0, minor versions may include
breaking changes; they'll be called out here.

## [Unreleased]

### Added

- Docker support: a `Dockerfile` (CPU, or NVIDIA GPU with `REQUIREMENTS=requirements-gpu.txt`),
  `docker-compose.yml` and a `docker-compose.gpu.yml` overlay. The app is published on 127.0.0.1
  only, keeps its settings and database in a `/data` volume and models in `/models`, and runs as
  an unprivileged user (`PUID` / `PGID`, default 1000). ffmpeg is included.
- A GitHub Actions workflow that runs the tests and publishes the CPU and GPU images to the GitHub
  Container Registry for each version tag.
- *Blur all images* setting: an NSFW filter that blurs every image and video in the app, e.g. for
  screenshots. Off by default.
- *Random* order on the tagging page keeps the same shuffle across pages, refreshes and visits
  (a seeded sort); a 🔀 button shuffles again. The next page now loads in the background in
  Random order too.
- An app icon (a blue tag with a #): the favicon and header logo on every page, the README logo,
  and an icon for iPhone and iPad home-screen bookmarks.
- README screenshots of the Tagging, Batch job and Missing tags pages, and `tools/screenshots.mjs`
  to retake them with images and names blurred.
- *Stash address for links* setting (`STASH_PUBLIC_URL`): where the browser opens Stash, for when the
  app reaches it at an address the browser can't, as in Docker.

### Changed

- Settings fixed by `STASH_URL`, `STASH_API_KEY` or `STASH_PUBLIC_URL` are shown as fixed on the
  Settings page and are no longer written into `config.json` when other settings are saved.

## [0.1.0] - 2026-12-15

First public release. Tested with Python 3.14 and Stash v0.32 (see the README's *Requirements*).

### Tagging page

- Tag images from Stash with SmilingWolf's WD v3 taggers (five sizes) or DeepDanbooru. Models are
  downloaded from Hugging Face the first time they're used.
- Runs on the CPU, or on an NVIDIA GPU with `run.ps1 -Gpu` (no system CUDA install needed).
  DirectML works for other DirectX 12 GPUs on Windows.
- Suggestions are pre-ticked by a general and a character threshold, with badges for tags already on
  the image, tags that will be created, and character and rating tags. Add tags by hand with
  autocompletion from Stash, or remove existing ones.
- Model tags are matched to Stash tags by name and alias. Naming options: underscores to spaces,
  Title Case and a tag prefix. Missing tags can be created automatically.
- Character tags become performers, matched by name, alias or disambiguation. The series picks
  between performers with the same name. Missing performers can be created.
- Series (copyright) tags are suggested for detected characters, using Danbooru. New series tags
  can go under a parent tag.
- New tags get their Danbooru wiki summary and a link as their Stash description.
- Hover cards show a tag's or performer's Stash or Danbooru description.
- Image ratings (5 stars, 10 stars or a decimal), a marker tag added to every saved image, a
  *Never suggest* list, and an option to mark images organized.
- Tag several images at once (Ctrl+click and Shift+click): shared suggestions ranked by their lowest
  confidence, and saving adds to each image's tags rather than replacing them.
- Image clips (mp4/webm) play as video and are tagged from their thumbnail, or from a frame taken
  with ffmpeg.
- The image list: untagged, not organized, without the marker tag, all, or a batch job's review
  queue. Search by path or title, a Stash library folder picker, sort with a direction toggle,
  30/60/100 images a page and a page jump. The filters are remembered.
- The list loads its images before their total, and the next page is loaded in the background.
  The next image is also pre-tagged.
- Keyboard shortcuts: `Ctrl+Enter` saves and moves on, `→` skips, `←` goes back, `Esc` leaves
  multi-select.
- Predictions are saved in the app's database by model and file MD5, so reopening an image is
  instant and a replaced file is tagged again.

### Batch jobs

- Run the model over every image matching a filter, in the background, one job at a time.
  Jobs survive restarts and come back paused.
- Three modes:
  - **Dry run**: writes nothing and shows what the rules would do.
  - **Auto-apply + review queue**: writes the images that pass the rules and queues the rest.
  - **Auto-apply only**: writes every image's confident tags.

  Writing only adds tags and performers. It never removes anything.
- Undo a job exactly, optionally deleting the tags and performers it created that nothing uses any
  more. Retry failed images. A job pauses itself if Stash keeps refusing writes.
- A review queue kept inside the app (nothing is added in Stash). It shows why each image was queued
  and what the job would have applied.
- Re-check one job's queue, or every job's, against Stash as it is now. Images that now pass are
  written, and the reasons and missing-tag counts are recounted.
- A job page with progress, speed and time left, why images were queued, the most common missing
  tags, the tags applied most, an activity log and every image's planned changes. Jobs can be run
  again or deleted.

### Missing tags page

- The tags, series and performers that keep images in the review queue, ranked by how many waiting
  images need them, with example images.
- Create them in Stash (with Danbooru descriptions), alias them to an existing tag or performer, or
  hide them. Works on one entry or a selection, with progress shown.
- When the list becomes empty, the page offers to re-check the waiting images.

### Tag accuracy page

- Every save records which suggestions you kept, dropped, ticked below their threshold, removed
  later or added by hand.
- Per-tag accuracy, with one recommendation per tag (never suggest, raise or lower its threshold,
  or don't auto-apply), made only when you click **Apply**. It also lists model blind spots.
- Per-tag thresholds are used by the tagger and as an extra bar for batch jobs.

### Setup and project

- `run.ps1` creates the virtual environment, installs dependencies, switches between the CPU and
  GPU builds, and warns when the app is opened to the network.
- `STASH_URL` / `STASH_API_KEY` environment variables override the settings file.
- A test suite (pytest) that needs no Stash, models, GPU or network, run with `test.ps1`.
- MIT license. README sections on local-only use, privacy (what's sent to Hugging Face and
  Danbooru), backups and the app's own database, and the models' sources and licenses.

[Unreleased]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/releases/tag/v0.1.0
