# <img src="static/favicon.svg" alt="" width="36" height="36" align="top"> Stash BooruTagger

[![Tests](https://github.com/WeedLordVegeta420/Stash-BooruTagger/actions/workflows/tests.yml/badge.svg)](https://github.com/WeedLordVegeta420/Stash-BooruTagger/actions/workflows/tests.yml)

A locally hosted web app that uses an AI tagger to suggest Danbooru-style tags for [Stash](https://stashapp.cc) images.
Supports manual workflows and automated batch jobs with options for reviewing tags before they are applied.
It also has a [Library](#library) for browsing and reading your Stash galleries, with a reader that
remembers your place in each one and keeps your reading statistics.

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

**Tag Details:** Fill in missing descriptions and images for your tags and performers, one at a time.
Descriptions come from the Danbooru wiki, and pictures from your own library, previewed as they'll be
cropped.

![The tag details page](docs/screenshots/tag-details.png)

**Tag Hierarchy:** Organize your tags under parent tags, using the implications Danbooru defines
(e.g. Cat Ears under Animal Ears), reviewed one parent at a time.

![The tag hierarchy page](docs/screenshots/tag-hierarchy.png)

**Library:** Browse your Stash galleries by studio, performer, tag, rating and reading status, and
read them in the app: one or two pages at a time, left to right or manga order, or as a webtoon.
Your place in each gallery is kept, and the Dashboard shows what to continue and how much you read.

![The Library's Galleries tab](docs/screenshots/library.png)

## Requirements

- **Python 3.10 or newer.** Developed on 3.14; the test suite also passes on 3.10 and 3.12.
- **Stash v0.32** (tested with a v0.32.0 development build). The app talks to Stash's GraphQL API,
  which can change between releases, so older or newer versions may not work fully.
- Windows for the `run.ps1` / `test.ps1` scripts; other systems can use the manual setup below, or
  [Docker](#docker) on any system (tested with Docker Desktop on Windows, engine 27).
- Optional: an NVIDIA GPU for much faster tagging (see [Models](#models)).

## Quick start (Windows)

Get the app with git rather than *Code → Download ZIP*: a clone updates with one `git pull`, and
you can always see or undo what changed. Install [Git for Windows](https://git-scm.com/download/win)
if you don't have it, then:

```powershell
git clone https://github.com/WeedLordVegeta420/Stash-BooruTagger.git
cd Stash-BooruTagger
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

**Updating:** stop the app (`Ctrl+C`), then run `.\run.ps1 -Update` (with your usual options, e.g.
`-Port`). It updates a git clone with `git pull` (or, for a copy downloaded as a ZIP, unpacks the
latest release over it), then starts the app. Your settings, database and models are kept, the
database updates itself, and new or changed dependencies are installed on the way.

Manual setup on any OS:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7860
```

Clone the repository first, as above. To update a manual setup: `git pull`, then run the
`pip install` line again.

## Docker

Docker runs the app with everything it needs (Python, ffmpeg, the model runtime) on Windows, macOS
or Linux, NAS systems and Unraid included. You need Docker Desktop (Windows, macOS) or Docker
Engine with the compose plugin (Linux).

You only need [`docker-compose.yml`](docker-compose.yml) (plus
[`docker-compose.gpu.yml`](docker-compose.gpu.yml) for an NVIDIA GPU): download them into a folder,
or clone this repository. They use the ready-made images published with each release.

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
docker compose up -d
```

and open <http://127.0.0.1:7860>. The first start downloads the image (~800 MB); the first tagging
downloads the model (~380 MB). `docker compose logs -f` shows the app's output; `docker compose down` stops it.

**NVIDIA GPU:** add the GPU file (a ~3 GB image, with its own CUDA libraries):

```sh
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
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

**Updating:**

```sh
docker compose pull
docker compose up -d
```

(with `-f docker-compose.yml -f docker-compose.gpu.yml` after `docker compose` for the GPU image).
The volumes are kept and the database updates itself. To stay on one version, use a version tag
such as `:0.4.0` (or `:0.4.0-gpu`) in place of `:latest`.

**Building the image yourself:** in a clone of this repository, swap the `image:` line for the
`build:` line in `docker-compose.yml` (the GPU file shows its build lines too), then start with
`docker compose up -d --build`, and again after each `git pull`.

## Configuration

Open **⚙ Settings** at the right of the navigation bar (`/settings`; saved to `config.json`, see
`config.example.json`). **Save** applies the changes and checks the connection to Stash again.
The `STASH_URL`, `STASH_API_KEY` and `STASH_PUBLIC_URL` environment variables override the file;
the Settings page shows them as fixed, and they're never written into it.

| Setting | Meaning |
|---|---|
| Stash URL / API key | API key is under *Settings → Security* in Stash (only needed if Stash has a login). |
| Stash address for links | Where your browser opens Stash, for the "Stash ↗" links. Only needed when the app reaches Stash at an address your browser can't, as in Docker. Blank: the Stash URL. |
| General / character threshold | Confidence at which a suggestion starts out ticked. The slider in the UI adjusts the general threshold for the session. |
| Underscores → spaces, Title Case, Tag prefix | How model tags (`long_hair`) map to Stash tag names. Existing Stash tags are matched case-insensitively by name **and alias**, so you can alias e.g. `Long Hair` to `long_hair`. |
| Create missing tags | Create tags in Stash that don't exist yet; otherwise they are skipped. |
| Show the Dashboard, its sections, and *Leave Continue reading after* (*Library dashboard*) | Whether the Library has its Dashboard tab (without it, *Library* in the top bar opens Galleries); which of Continue reading, Recently finished and Reading statistics it shows; and after how many days without reading a gallery you're partway through leaves Continue reading (default 60; 0: never). Reading it again brings it back. |
| Ratings (*Library*) | How every rating is shown and entered: 5 stars, 10 stars, or a decimal 0.0–10.0. It applies to the rating above *Save & next* on the Tagging page and to galleries, studios and performers in the Library. Stash stores ratings as 0–100 (a star is 20 or 10; 7.5 is 75). On the Tagging page, click the current star again (or ×) to clear; ↺ undoes the change. The rating is saved with the tags; with several images selected it applies to all, and "mixed" ratings are left alone unless you set one. |
| Danbooru wiki descriptions for new tags | Tags the app creates (from the tagger or a batch job) get the Danbooru wiki summary and a link to the page as their Stash description. Looked up by the model's tag name, so Title Case or a prefix don't matter. The marker and series parent tags are left blank, as are tags with no wiki page. |
| Suggest characters / Create missing performers | Character tags from the model become **performers**. `rem_(re:zero)` is matched case-insensitively against performer names, aliases and "Name (Disambiguation)"; the series picks between same-named performers. New ones are created as `Rem`, disambiguation `re:zero`, with `rem_(re:zero)` as an alias. |
| Suggest series tags / Parent tag for new series tags | For each detected character the app asks Danbooru which series (copyright) tags are on ≥ 60% of that character's posts (`korra` → *The Legend of Korra*), and suggests them with the character's confidence and threshold. Names are matched to Stash with a leading "The" or a "(series)" suffix dropped, so *Legend of Korra* matches. Lookups are saved in the database (refreshed after 90 days; "no series" after 14). New series tags can be created under a parent tag such as *Copyright*. Add a series' Danbooru name (e.g. `avatar_legends`) to *Never suggest* to hide it. |
| Marker tag | Tag added to every image you save (e.g. `AI Tagged`), handy for filtering. |
| Never suggest | Model tags to hide (e.g. `simple_background`). |
| Blur all images | Blurs every image and video on every page (an NSFW filter), e.g. for screenshots for documentation or support. Off by default; tagging works the same. |

## Using it

The app opens on the **Dashboard**:

- **Tagging progress** over your whole library. Choose what counts as done: an image with at least
  one tag, one marked organized, or one with your marker tag. Its buttons start tagging the rest,
  by hand or in a batch job. Image counts take a few seconds on a large library, so they're kept
  for five minutes; **⟳ Refresh** counts again.
- **Waiting for you**: what each page has left to do, with a link to it. That covers images in the
  review queue, missing tags and performers, tags and performers without a description or image,
  parent tags to review, possible duplicates and accuracy recommendations.
- **Batch jobs**: a running job's progress, and the latest jobs with their review queues.

Everything is counted live from Stash and the app's database; the dashboard stores nothing.

Tagging images one at a time is on the **Tagging** page (`/tagging`):

1. Pick a list on the left (*Images with no tags*, *Not organized*, *All images*, or a batch job's
   *Review queue*) and optionally search by path or title. 📁 picks a Stash library folder.
   Choose 30, 60 or 100 images per page; the next page loads in the background. *Random* keeps
   its order across pages; 🔀 shuffles again.
2. Click an image. The model runs, and the next image is pre-tagged in the background.
3. Tick or untick suggestions. Badges mark tags already **on image**, **new** ones (created on save)
   and character, series and rating tags. Remove existing tags with ×, or add tags by hand
   (autocompleted from Stash).
4. **Save & next** (`Ctrl+Enter`) saves the image's tags. `→` skips and `←` goes back.

Image clips (mp4/webm) are tagged from their thumbnail, or from a frame taken with ffmpeg when
Stash has no thumbnail for them.

### Tagging several images at once

Ctrl+click thumbnails to add or remove them, or Shift+click to select a range. The model runs on
every selected image.

- **Shared suggestions** lists only what was suggested for *every* selected image, ranked by its
  lowest confidence.
- Existing tags show how many of the images have them (e.g. `Ponytail 2/5`).
- Saving **adds** the ticked items to every image and removes only what you removed with ×; each
  image keeps its other tags.
- `Esc` goes back to one image; clicking a tile opens that image on its own.

### Tag accuracy (learning from your reviews)

Every save records which suggestions you kept, dropped or added by hand. Hovering a suggestion shows
how often you've kept it.

**Accuracy** (`/accuracy`) shows, per tag, how often you kept it and at what confidence. Once a tag
has at least 10 saves it recommends one change, made only when you click **Apply**:

- **Never suggest**: dropped at least 80% of the time.
- **Raise its threshold**: to the lowest value at which you kept at least 90% of what passes.
- **Lower its threshold**: you often ticked it below its threshold.
- **Don't auto-apply**: dropped or removed at least 3 times (30%) even at ≥ 0.85 confidence.

Tags you keep adding by hand are listed as model blind spots. A tag's own threshold pre-ticks it in
the tagger and is an extra bar for batch jobs; "don't auto-apply" tags are never applied by jobs.
Thresholds can also be set or reset by hand on the page.

## Library

The **Library** browses and reads your Stash galleries in the app, with tabs for its **Dashboard**,
**Galleries**, **Studios** and **Performers**. *Library* in the top bar opens the Dashboard
(`/library/dashboard`), or Galleries (`/library`) when the Dashboard is hidden in Settings.

- **Dashboard**: where you are and how much you read. Each section can be hidden under
  *Settings → Library dashboard*, and so can the whole tab.
  - **Continue reading**: the galleries you're partway through (rereads too), most recently read
    first, with your place on the cover. The cover opens the reader there; the name goes to the
    gallery's page. The × on a cover takes it off the shelf (with **Undo**) without forgetting
    anything: it's back the next time you read it. A gallery not read for 60 days drops off the same
    way (the number of days is a setting; 0 keeps them all).
  - **Recently finished**: the last galleries you finished and when (the cover's badge shows how
    many times, e.g. *✓ Finished ×2*); **Read again** starts one over.
  - **Reading statistics** over 7 days, 30 days, 12 months or all time: time read, pages read,
    galleries finished and days read (with your current streak), each compared with the period
    before; time read per day (per week over the longer ranges), with the numbers on hover and as
    a table; the studios and performers you read most; and the galleries you've reread most.
    Days are your own (the browser's time zone). Galleries finished before this version count once,
    on the day you last read them, in *All time* only. Incognito reading is never counted.

- **Galleries**: covers in a grid, searchable by name or path, and filtered by studio, performer, tag,
  rating, favorites and reading status (unread, in progress, finished). The ♡ on a card (or
  **♥ Favorite** on a gallery's page) marks a favorite: it adds or removes the gallery's *Favorite*
  tag in Stash, made the first time it's needed. Order by recently added, name, pages,
  rating, date, recently read or random. Untitled galleries are named from their file: for
  `(C84) [Circle (Artist)] Title (Series) [English].zip` the name is *Title*, with the circle and the
  series as labels. **✕ Clear** (shown while any filter is set, here and on the Studios and
  Performers tabs) clears the search and filters, keeping the order and page size.
  **☑ Select** (beside the pager; also on a studio's or performer's galleries) turns clicks on
  covers into picking them (Shift-click picks a run, **All on page** the whole page); picks stay
  while paging and go when the filters change. **✓ Mark read** or **Mark unread** then marks them all
  at once (unread asks first, as it forgets their place and read counts). **Done** or Esc stops
  selecting.
- **Studios** and **Performers**: each with its picture or, without one, the cover of its first
  gallery (marked 🖼). Shows the number of galleries and images, and your reading of them ("Read 5
  of 120 · 2 In Progress"). Search by name, filter by favorites, rating and reading, and order by
  name, galleries, images, rating, recently added, recently read or random. Those without galleries
  are left out unless *Include ones without galleries* is ticked. The ♡ on a card marks a favorite
  in Stash.
- **A studio's or performer's page**: its details, aliases and tags, **Continue** for the gallery
  of theirs you were reading last, its rating and favorite (saved in Stash), and its galleries in
  the same grid as the Galleries tab. Above them, its **image tags**: the 20 tags on most of its
  tagged images, with the share of those images each is on (counted over a random sample of 5,000
  when there are more; the marker tag left out). A studio's page also shows the characters most
  often in its galleries.
- **A gallery's page**: its details, **Read** (or **Continue** where you stopped), its rating and
  *Organized* (saved in Stash), its pages, and **Tag these images**, which lists them on the Tagging page.
- **The reader**: one page or two side by side, left to right (Western) or right to left (manga),
  fitted to the screen's height or width, or at actual size. With two pages the cover is shown alone
  so the spreads pair up as in the book; wide pages (already a spread) and clips are always alone.
  - **Webtoon** mode shows every page in one long vertical strip, with no gaps, for long-strip
    comics. Pages keep their own width (fit to the screen if wider), or fill it at *Fit width*.
    Scroll to read; Space, PageDown, the arrow keys and the sides of the screen move a screen at a
    time. The page at the top of the screen is where you are. Clips play while on screen.
  - Turn pages with the arrow keys (in manga order ← goes forward), Space / PageDown, the mouse
    wheel, swiping or clicking the left or right side of the screen; Home / End, F for full screen,
    Esc to go back. Turning past the first or last page says so; turning again within five
    seconds goes back to the gallery's page. The controls start hidden; clicking the middle of the
    screen (or C, or Enter) shows or hides them. The slider at the bottom jumps anywhere and
    previews the page under the mouse.
  - Clips play muted and on a loop, and clicks on them work as on a picture. Their controls are in
    the footer with the rest: play/pause (Space), the position, sound on/off (M), which stays as
    set for the next clip, and the volume, which is remembered between visits. At *Actual size* a clip still fits the screen.
  - **Read incognito** on a gallery's page opens the reader where you are without saving anything:
    not your place, the reading time, or reader choices. **Mark as read** counts a gallery as
    finished without reading it here.
  - A finished gallery stays finished when you read it again: its page offers **Continue** from
    where the reread got to, and the Library shows its progress. Each time you reach the end
    counts as another read (shown as "Read 2 Times" and "✓ Finished ×2"). **Mark unread** clears
    the place and the count.
  - The defaults are under *Settings → Reader*. Changing them in the reader keeps them for that
    gallery only; **Use my defaults** forgets that gallery's own choices.

Reading is kept in the app's database, not in Stash: where you are in each gallery, when each was
finished, and for each sitting the pages read and the time spent reading (pauses over five minutes
left out), which the Dashboard's statistics are counted from. Ratings, favorites and *Organized*
are saved in Stash.

## Batch jobs

**Batch jobs** in the navigation bar opens `/batch`, pre-filled with the list you were looking at. A
job runs the model over every matching image in the background, one job at a time. It survives restarts and comes
back paused.

- **Modes**
  - **Dry run** writes nothing and shows what the rules *would* do.
  - **Auto-apply + review queue** writes images that pass the rules and queues the rest for review
    in the app (nothing is added to them in Stash).
  - **Auto-apply only** writes every image's confident tags and queues nothing.

  Jobs only ever *add* tags and performers, never remove anything, and ask for confirmation before
  writing. The marker tag, if set, goes on every image a job processes, so the "without marker tag"
  list skips them next time.
- **Rules**, fixed when the job starts:
  - Applied automatically: existing tags at ≥ 0.85 confidence, existing performers and their series
    at ≥ 0.95. Missing tags and performers are created only at or above the auto-create threshold
    (default: never).
  - Queued for review: a confident tag or likely performer that isn't in Stash yet, a likely
    character below the auto-apply threshold, or fewer confident tags than the minimum.
- **Undo job** removes exactly what the job added, and can delete the tags and performers it created
  if nothing else uses them.
- **Retry failed** processes a job's failed images again. A job pauses itself if Stash refuses 10
  writes in a row: fix Stash, then Retry failed and Resume.

The job page shows progress, why images were queued, the most common missing tags and the tags
applied most (see the [screenshot](#screenshots)). Click a result to open it in the tagger.

### Review queue

To review queued images, pick **Review queue** in the tagging page's list, then *All jobs* or one
job, or click **Review N waiting** on a job's Batch page. Each image shows why it was queued, and
suggestions the job would have applied are marked **auto**. Saving an image, even unchanged, takes it
out of every job's queue, and an image a newer job writes leaves older jobs' queues too.

**Re-check** (on the Batch page, or next to the job picker) runs a job's rules again on its waiting
images, against Stash as it is now: tags, aliases and performers you've added since, and your
current *Never suggest* list and tag thresholds. Images that now pass are written, and the rest stay
queued with updated reasons. Pause a running job before re-checking it; *All jobs* re-checks every
writing job with images waiting.

### Missing tags

**Missing tags** (`/missing`) lists the tags, series and performers the model was confident about
that aren't in Stash, the main reason images get queued. They're ranked by how many waiting images
each holds up, with example images. For each:

- **Create** adds it to Stash: tags with their Danbooru description, series under the series parent
  tag, characters as performers.
- **Alias…** makes it match an existing tag or performer from now on.
- **Hide** adds it to *Never suggest*.

Tick several to create or hide them at once; ticks are kept across pages. When the list becomes
empty, the page offers to re-check the waiting images, so the ones you unblocked get tagged.

## Tag details

**Tag details** (`/details`) helps fill in the tags and performers in Stash that have no description
or no image. The most-used ones come first in a list; pick one and it opens beside it:

- **Description**: the Danbooru wiki summary is filled in as soon as you arrive; edit it as you like.
  For performers it's only looked up once Danbooru confirms the character (so "Fern" gets Fern from
  Frieren, not the plant).
- **Image**: pictures from your own library (clips are left out). *Highest confidence* shows the
  images the model has checked, the ones it's surest show the tag or character first; *Random* shows
  images that have it in Stash, and *Shuffle* (R) a different set. Pick one to see it cropped as it
  will be saved: square for tags, portrait for performers. *More pictures…* shows the next ones.
- **Save & next** (Enter) saves and moves on; the next entry is already loaded. **Skip** (S) hides one
  you want to leave as it is. 1–9 pick a picture, ↑ / ↓ move through the list.

**Auto-fill…** fills many at once, after a preview: descriptions from Danbooru, and images only
where the model is at least 80% sure a picture shows it (the rest are left for you to pick).

Only empty fields are filled: an existing description or image is never replaced.

## Tag hierarchy

**Tag hierarchy** (`/hierarchy`) suggests parent tags for your Stash tags from Danbooru's *tag
implications*: Danbooru says `cat_ears` implies `animal_ears`, so *Cat Ears* can go under *Animal Ears*.
Suggestions are grouped by parent, most images first:

- Tick the tags to put under it (all are ticked at first); unticked ones are remembered.
- A parent that isn't in Stash yet is marked *new*: rename it if you like, and it's created (with its
  Danbooru description) when you apply.
- *Also put it under* places the parent itself in your own structure, e.g. under *Body*.
- **Apply** (Enter) adds the links and moves on; **Skip** (S) hides a parent you don't want.

Parent links are only ever added: a tag's other parents are kept (Stash tags can have several), and
links that would make a loop are left out. Only a tag's own name is looked up, not its aliases.

The first visit asks Danbooru about every tag (about one request per 100 tags, a second apart, so a
minute or two), with progress shown. The answers are saved and refreshed after a month, or now with
*Refresh from Danbooru*.

### From tag groups

Switch to **From tag groups** to organize tags into categories from Danbooru's
[tag groups](https://danbooru.donmai.us/wiki_pages/tag_groups) (*Hair styles* › *Ponytails* ›
*Side Ponytail*). Only groups that list some of your tags are shown, most images first, and only your
tags in them:

- **The group's parent tag**: one of your tags (one named like the group is picked for you), or a new
  one.
- **Headings**: each heading of the group page can get a parent tag of its own (under the group's), or
  put its tags straight into the one above. Tick the tags to place; unticked ones are remembered.
- **What applying does** shows the result as a tree before you apply.

The mapping is kept in Stash, as an alias on the parent tag: `tag group:hair styles` for the group,
`tag group:hair styles/hairstyles/ponytails` for a heading. You can see it, change it or remove it in
Stash, and picking another tag here moves the alias. The prefix keeps these aliases from ever matching
a model's tag.

With *Put new tags under their Danbooru tag group's parent tag* on in Settings, tags the app creates
later (in the tagger, batch jobs or Missing tags) go under the parent tag of the most specific mapped
heading or group that lists them.

The group pages (about 90) are read from Danbooru once, a second apart, and refreshed after a month.
Nested bullets on the pages (*crown* › *diadem*) aren't used as links: a tag just belongs to its
heading.

## Duplicates

**Duplicates** (`/duplicates`) finds tags and performers that are probably the same, and merges them
one group at a time. Likely duplicates come first:

- **Tags:** names Danbooru treats as one tag (*China Dress*, *Chinese Dress* and *Qipao*); names that
  differ only in case, spaces or underscores; singular and plural (*Braid* / *Braids*). A pair is left
  out when Danbooru has both as separate tags (*Arm Up* and *Arms Up*), and emoticons (*:3*, *;3*) are
  only matched exactly.
- **Performers:** the same name with the words in another order (*Yazawa Nico* / *Nico Yazawa*), the
  same name where one has no series, or an alias of one that is another's name. The same name in two
  different series (*Amber* of two games) is never suggested.

For each group, choose the one to keep (Danbooru's current name, or the one with a series, is picked
for you), untick any that aren't the same, and choose its name, series, description and image. *After
merging* shows the result before you merge. **Not duplicates** (N) hides a group for good.

Merging uses Stash's own merge, which moves every image, scene and gallery to the kept entry and
deletes the others. Stash drops some things on the way, so the app puts them back:

- the merged names (and their aliases) become aliases of the kept one, so the model's tags still match
  it; this includes the *tag group:* aliases of the Tag hierarchy;
- a merged tag's parents and children move to the kept tag (links within the group, and any that would
  make a loop, are left out: the preview says which);
- the description and image you chose.

A merge can't be undone. *Merged (log)* lists every merge with what each entry looked like before it.
Batch jobs forget the merged-away entries, so undoing an older job never removes or deletes the kept
one.

To keep duplicates from coming back, the app also matches a model tag to your tag when Danbooru gives
it another name (the model says *braids*, you have *Braid*), checking Danbooru just before it would
create a new tag, and finds a performer with the name the other way round.

## Troubleshooting

The status next to the title shows *Not connected* when the app can't reach Stash; hover over it to
see why.

**"Cannot reach Stash at …"**: check the Stash URL in Settings (including the port), and that
Stash is running. In Docker, `localhost` is the container itself: set `STASH_URL` as described in
[Docker](#docker), and use `http://host.docker.internal:9999` for a Stash that runs on the same
computer outside Docker.

**"Stash rejected the request: check the API key."**: Stash has a login, and the key is missing or
wrong. Copy it from *Settings → Security* in Stash into the app's Settings (or `STASH_API_KEY`).

**PowerShell won't run `run.ps1`**: run `powershell -ExecutionPolicy Bypass -File run.ps1`.

**"Only one usage of each socket address" / "address already in use"**: another program uses port
7860. Start the app on another port, e.g. `.\run.ps1 -Port 7861` (in Docker, change the first
number in `ports`).

**Tagging fails while the model downloads**: the first use of each model downloads it from Hugging
Face (~380 MB for the default). Check your internet connection and try again; a finished download
is kept in `models/`.

**The suggestions say "CPU" although you have an NVIDIA GPU**: run `.\run.ps1 -Gpu` once to install
the GPU build (in Docker, add `docker-compose.gpu.yml`). If it still says CPU, update the NVIDIA
driver; the app falls back to the CPU when the GPU can't be used.

**"This clip has no thumbnail and ffmpeg was not found"**: install ffmpeg and add it to `PATH`, or
let Stash generate thumbnails for its clips. The Docker images include ffmpeg.

**The image list is slow**: Stash takes a few seconds to list a very large library. The images show
before the total is counted, and the next page loads in the background. Narrowing the list with a
search or folder (📁) makes it faster.

**No series suggestions or tag descriptions**: they come from Danbooru. When Danbooru is unreachable
or rate-limiting, saved answers are used and new lookups wait; tagging still works without them.

**A batch job is paused**: jobs come back paused after a restart, and pause themselves when Stash
refuses 10 writes in a row. Click **Resume**; after a Stash problem, fix it first and click **Retry
failed** for the images that failed.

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
~13 ms per image in batches of 8, versus ~410 ms on CPU. Batch jobs run at about 20–25 new images a second on the same card.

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

GitHub runs the suite on every push and pull request: Python 3.10 and 3.14 on Linux, and 3.14 on
Windows (`.github/workflows/tests.yml`).


### Screenshots

The screenshots above are taken by `tools/screenshots.mjs` (Node 22+, with Chrome or Edge
installed). Run it against a copy of the app with *Blur all images* on; it blurs tag, performer and
file names too, and stops without saving if anything it should blur isn't:

```sh
node tools/screenshots.mjs --url http://127.0.0.1:7860 --job 10   # --job: the batch job to show
node tools/screenshots.mjs --url http://127.0.0.1:7860 --only library.png   # just some of them
```

## Changes

See [CHANGELOG.md](CHANGELOG.md) for what each release added or changed.

## License

[MIT](LICENSE). The models the app downloads have their own licenses (see [Models](#models)).
This project isn't affiliated with Stash, Danbooru, Hugging Face or the model authors.
