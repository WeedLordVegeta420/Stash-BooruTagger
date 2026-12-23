# Changelog

All notable changes to Stash BooruTagger are listed here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0, minor versions may include
breaking changes; they'll be called out here.

## [Unreleased]

### Added

- **Reader keys for the page's marks:** L ♥ the page, O adds an O, and + / − move its rating up or
  down a step.

## [0.13.0] - 2026-12-22

### Added

- **Saved filters as Dashboard shelves:** ★ Saved in Galleries (and on studio, performer and tag
  pages), Images, Studios, Performers, Series and Collections saves the filters showing now under a
  name. Each is a shelf on the Dashboard (its first dozen, See all) that you can rename, move, hide or
  delete there; the ★ Saved menu opens them again, or updates one to the filters showing.

### Changed

- **The Series and Collections lists filter and page like Galleries:** Read or not, a rating and ♥
  Favorites filter (series), ✕ Clear, Random with 🔀, and 30/60/100 a page with page buttons. The
  choices are remembered.

### Fixed

- **WD EVA02 2026 Canary saw colors wrong:** it was given red and blue swapped, so it found blue skin
  (and blue-skinned characters) on most images. Its predictions saved before this fix should be
  discarded so they're made again (Settings → Storage lists them by model).

## [0.12.0] - 2026-12-21

### Added

- **Settings → Storage**: what takes room in the app's database, and two ways to keep it down. A
  finished tagging job's plans (what it decided for each image) are trimmed 30 days after it ended,
  keeping each image's result, Undo, and everything still waiting for review; **Trim now** does it at
  once. **Compact now** gives the freed room back to the disk.
- **Edit many galleries at once** (☑ Select → ✎ Edit…, in Galleries and on studio, performer and tag
  pages): add tags and performers, take off any they have, set or clear the studio and rating, and
  mark them favorite or organized, with what will change shown first and Undo afterwards.
- **On Deck** on the Dashboard: the next part of each series you've started (after the furthest
  part you've finished, and not started yet), the series read most recently first. It can be
  hidden in Settings → Library dashboard.
- **Tag a gallery from its page**: a Tagging line on a gallery's page says how many of its images
  have no tags yet, and Tag them… starts a batch job on just that gallery's images (dry run,
  auto-apply + review, or auto-apply only, with your usual rules). The line shows how far the job
  is; when it's done, the review queue and "From its images" are shown again, to put the tags its
  pages share on the gallery. Works for every gallery, also those with no folder.
- **Series ratings and favorites**: rate a series and mark it ♥ on its page or its card (kept in
  the app); the Series list sorts by rating too. Auto-rating rates series as well, from their parts
  (one vote each, with their parts' boosts), and never changes a series rating you set.

### Changed

- **Library pages made consistent:** a gallery page's Back goes to the page you opened it from (and
  says which); Studios and Performers sort by 💦 O count, as do unordered collections; the Series and
  Collections lists say "Recently added" and "Parts"/"Galleries"; the gallery page's **Open in Tagging**
  (was Tag these images) lists the gallery's own images, so zips work too; the image page has the
  Stash ↗ button in its header like the others.

### Fixed

- A gallery's Similar lists (its page, the reader's end) use its tags and performers, and its pages',
  as they are now: a performer or series tag just added counts at once. They used to wait for the
  next daily rebuild of the similarity index.

## [0.11.0] - 2026-12-20

### Added

- **Series suggestions** (Tools): galleries that look like the parts of one story (names that match
  once "2", "Vol. 2", "Part 2", "#2", "第2話"… are taken off, by the same studio or circle, in the
  same language), to trim, order and make into a series, or add to the series their other parts
  are in; "Not a series" is remembered. A gallery's page says when it looks like part of one.
- **Collections**: your own shelves of galleries, in your order or sorted like the Galleries list
  (a choice per collection). Add from a gallery's page (+ Collection), from ☑ Select (with
  🔖 Want to read beside it), or in a collection's ✎ Edit.
- **Want to Read**: one queue of galleries to read next, in your order. 🔖 on a gallery's card or page
  adds it (a series part offers the series' other unfinished parts too); Galleries → 🔖 Want to Read
  shows it with ⇅ Reorder, and a Dashboard shelf. Finishing a gallery takes it off
  (Settings → Library).
- **Series**: put galleries in order as the parts of one story. You choose what's in a series and
  its order; they're kept in the app (Stash's Groups hold only scenes).
  - **Series** beside Galleries lists them all, with their parts and how far you've read, sorted
    by recently changed, recently read, name, newest, size or progress (Collections too).
  - A series' page shows its parts in order with Start, Continue or Next, and ✎ Edit to name it,
    add and order its parts (drag or ↑↓), and pick its cover.
  - A gallery's page shows its series and its part (with the parts before and after); + Series
    puts it in a series (picked from a list the search narrows, or a new one), moves it to another,
    or changes its part, and × takes it out.
  - The reader offers the next part first when you reach the end, and says when an earlier part
    isn't finished yet.
  - **One card per series** in the Galleries filters shows each series as one card.

### Changed

- Gallery, performer, studio and tag pages: Rating, Favorite and Organized sit just under the title.
- Star ratings show the rating a click would set while you hover over a star (on the current one,
  "clear"); the separate × to clear a rating is gone: click the current star again, or empty the
  0.0–10.0 box.

## [0.10.0] - 2026-12-20

### Added

- **Merge a tag or performer from its page** (**Merge…**): pick the others to merge with it, choose
  which one is kept and its name, and see the result first, as in Tools → Duplicates.

- **Rating ribbons on a gallery's pages**: a rated page shows its rating across its top left corner,
  as other cards do.

- **Delete a tag or performer from its page** (**Delete…**): it's deleted in Stash, after a popup shows
  how many images and galleries lose it. Its name and aliases go on Never suggest at the same time
  (each can be unticked), so tagging doesn't bring it back.
- **Taking tags off a gallery, studio or performer in ✎ Edit** offers to add them to its never-copy
  list, if they aren't on it yet, so copy jobs don't put them back (and drops them from the page's
  From its images).

- **Images on a performer's or studio's page**: a row of a random dozen of its images, as on a
  tag's page, with **See all** (and its image count) opening them all in the Images view.

- **Copy image performers to galleries**, a batch job of its own, with its own defaults
  (Settings → Copying tags up). A performer goes on a gallery when it's on at least 25% of its
  tagged images, rather than the tags' 50%. Copying tags to galleries now copies tags only.
  Keeping new images tagged runs both after each automatic job, and a gallery's page uses both rules.
  **Update galleries…** at the end of an image job starts both too, and **Dry run…** sets up a dry
  run instead.

- **Rate galleries, performers and studios from your rated images**, a new kind of batch job (like
  Stash's Auto Rater plugin, but for images and galleries).
  - A gallery gets the average of its rated pages, pulled towards your library's average. Performers
    and studios get one vote per gallery.
  - Small boosts are added for favorite pages, O counts and reading, plus a flat one for a gallery,
    performer or studio marked as a favorite itself.
  - It never changes a rating you set: the app remembers what it wrote, and changes only ratings
    that are empty or still its own. A first run can be told to replace the ratings already there.
  - A dry run shows each old and new rating, and Undo puts the old ones back.
  - Once ratings are written, they're kept up to date as you rate in the app, and every hour for
    ratings made in Stash.
  - Pages mark a rating the app set with **auto**. Everything is adjustable under
    **Settings → Ratings**.

- **Edit a gallery on its page.** ✎ Edit turns its details into a form: title, date, studio,
  performers, tags, links, details and the cover (click a page to make it the cover, or give the
  choice back to Stash). One Save writes it all to Stash; Cancel drops it. Typing a studio,
  performer or tag that isn't in Stash offers to create it, which happens when you save. The
  gallery's links now show on its page too.
- **Edit a studio, performer or tag on its page**, the same way: ✎ Edit, one Save, Cancel.
  - Studios: name, aliases, parent studio, tags, links, details.
  - Performers: name, disambiguation, aliases, gender, birthdate, country, hair and eye color,
    height (now shown on the page too), tags, links, details.
  - Tags: name, aliases, description, parent and child tags.
  - The picture, as in Stash: from a file, a web address or the clipboard, or cleared; pasting an
    image at any time while editing sets it too. New tags and parent studios are offered to create.
  - **Crop…** crops the picture to the 2:3 shape the cards show it in: a frame to drag and resize.
    It works on a new picture, the current one, or (with none) the first gallery's cover.
- **Accept a performer most of the gallery has**: a Tag images job rule (on by default, its default
  in Settings) that applies a performer scored below the auto-apply threshold when at least 75% of
  the other pages of one of the image's galleries have them. The model must still have given it at
  least the rule's threshold (blank: the character threshold), and the series comes along. It also
  applies when re-checking a review queue, older jobs' included, so a gallery's stragglers clear once
  its other pages have the performer.
- **Don't add the marker tag**: a Tag images job option (off by default) that leaves the marker
  tag off the images the job writes to or checks, for example on a characters-only job, so a later
  job over *Without the marker tag* still includes them. Re-checking such a job, and saving its
  images in review (with the model menu on *Each image's job model*), leave it off too.

### Changed

- **A gallery's, studio's, performer's or tag's page has its buttons** (✎ Edit, Merge…, Delete…,
  Tag these images, Stash ↗) **at the top right**, in the bar under the menu, instead of beside its
  rating. They're hidden while the Edit form is open.

- **Tagging: the tags panel starts at its top on each new image**, rather than staying scrolled
  down from the last one.

- **Batch jobs: New job and Automatic jobs are popups.** **+ New job** in the page bar opens the
  form (as do Run again… and Dry run…), and **Automatic jobs** (showing On, Off or Paused) opens
  Keep new images tagged. The sidebar is now just the job list. Start job and Cancel stay in view
  while the form scrolls. The kind of job is picked from a dropdown.

- **Ratings show on the cards**: a ribbon across the top left corner of each rated gallery, image,
  studio and performer card, with the rating out of 10, in Stash's rating colours (grey through
  gold and orange to red), with 10 in a colour of its own. Hovering the card
  hides it, to see the picture whole. The rating is no longer in the gallery card's line of text.

### Fixed

- **Batch jobs: the Activity log stays open** while a job runs, instead of closing at every
  refresh. It also keeps its place, or follows the newest lines when it's scrolled to the end.

- **A page that's also in other galleries is in its right place in the reader.** An identical file
  in several zips (a scanlator's credit page, say) is one image in Stash with a file in each, and
  the reader sorted it by whichever file came first, often another gallery's. It could jump to the
  front, where, being wide, it also threw two-page spreads off by one.
- **A job's image count is taken again when it starts (and when it resumes).** It was counted when
  the job was made, so a job queued behind another on the same images (say, one for images with
  no performers behind one that gives them performers) finished well short of its count, though it
  had done every image still matching.
- **Deleting an image no longer stops a job's re-check.** Stash refuses a whole request for
  several images if one of them is gone, so the re-check paused on "Couldn't read images from
  Stash" every time. Deleted images are now left out (and counted as no longer in Stash). The same
  fix covers the other places that read images by id, like the Similar lists, copying tags to
  galleries, studios and performers, and checking a studio write after Stash times out.
- **A tag, studio or performer filter no longer jumps to a shorter name while you type.** Typing
  "Cum on Back" stopped at "Cum", because that is a tag too. A name is now taken when you pick it
  from the suggestions or press Enter (in the Library's filters and on the Batch jobs page).
- **Tools → Overview no longer swamps Stash on a large library.** Its cards asked Stash for every
  tag with its image count several times over, all at once, and again each time the page came back
  into view (about 100 seconds of Stash's time on 6 million images). The tag list is now asked for
  once and shared, the slow cards take turns and are kept for 10 minutes (or until the app changes
  a tag or performer; ⟳ Refresh counts them again), so opening the page costs about 40 seconds of
  Stash's time, and coming back to it nothing.
- **A characters-only job no longer clears older jobs' review queues.** Writing to an image (or
  finding nothing to add) took it out of every older job's queue, though such a job never looked at
  its other tags. Re-checking the older job still drops the images whose only reason was a character
  added since.

## [0.9.0] - 2026-12-18

### Added

- **More models**, each downloaded the first time it's picked:
  - **WD EVA02 2026 Canary**: ashen-sensored's retraining of WD EVA02 Large v3 on Danbooru up to May
    2026 (16,473 tags, about 6,000 of them new), in Misaka41Z's ONNX conversion (a fixed revision,
    checked against the original). Its scores run higher than the other WD models'.
  - **Camie Tagger v2**: 70,527 Danbooru tags. Series tags are suggested as tags; its artist, year
    and meta tags are left out.
  - **DanbooruTagQuery L/16 and B/16**: DINOv3 models with 11,424 tags, series included. L/16 scores
    above WD EVA02 Large in its author's tests; B/16 is smaller and faster. They give no rating tags.
  - **PixAI Tagger v1.0**: 30,877 Danbooru tags (8,308 characters) to May 2026, at 1008 x 1008, in
    Mexes' ONNX conversion (a fixed revision, checked against the original). The slowest here, and the
    most characters recognised on a sample of 1,496 images. Series are suggested as tags; its
    artist-style and meta tags are left out.
- **See all similar galleries**: the similar galleries lists on a gallery page (and at the end of
  the reader) link to the Galleries view, listing every gallery like that one, most alike first,
  with a switch between same characters and similar content.
- **↗ on a gallery's pages**: opens that image's own page, as on Images (clicking the page still
  reads from it).

- **Tag images job defaults in Settings**: the mode, limit and rules a new Tag images job starts
  with (auto-apply and auto-create thresholds, and when to queue an image). Keeping new images tagged
  uses the rules too.
- **Suggested thresholds for each model**: changing the default model in Settings fills in that
  model's general and character thresholds and its job auto-apply thresholds. They were measured on
  1,496 random images as the scores at which each model is as strict as WD ViT at the defaults.
- **Characters-only jobs**: a Tag images job can look only at characters and series, leaving the
  model's other tags alone, and pick **Images with no performers**: for a second pass with a model
  that knows newer characters.
- **Review follows the job's model**: in a review queue the model menu starts on each image's job
  model (the default model if that one has been removed); a characters-only job's images show only
  their characters and series.
- **A Models page in the help**: what each model knows, its speed, and its pros and cons.

### Changed

- The **See all ›** links on the similar lists sit right after the list's name and count.
- **A blank auto-apply threshold means never**, on a Tag images job and in its Settings defaults:
  images with those tags (or performers) are queued for review instead, and nothing is created. A
  tag then counts as confident at the Settings threshold that pre-ticks it.
- **DanbooruTagQuery runs one image at a time in jobs**: in batches it needs 2–4 GB more GPU memory
  per image (8 don't fit in 12 GB) and gains little speed.

### Removed

- **DeepDanbooru.** It needed TensorFlow on top of everything else and tags less well than the
  other models. If it was your model, the default model is used instead; its saved results are kept.
- **WD ConvNeXt and ViT Large v3.** They added little: ConvNeXt knows the same tags as ViT, barely
  more accurately, and ViT Large is as big and slow as EVA02 Large but less accurate. As with
  DeepDanbooru, the default model takes over if one was yours.

### Fixed

- **A series found through its characters missed a tag Stash has under another Danbooru name**
  (Konosuba for kono_subarashii_sekai_ni_shukufuku_wo!): it was offered as a new tag, and with
  models that suggest series themselves it appeared twice.

## [0.8.0] - 2026-12-17

### Added

- **Tags in the Library** (new top-bar tab, after *Performers*): every tag in use on galleries or
  images (*Show* narrows it to galleries or images, or widens it to every tag), with its picture or
  a stand-in (its first gallery's cover, or its first image), gallery and image counts, and your
  reading of its galleries. Search names and aliases, pick a *Parent* to list its child tags (a
  card's "N child tags" does the same), ♥ favorites, and order by name, counts, recently added,
  recently read, Read time or 💦 (its images' O counts added up).
  - **A tag's page**: its description, aliases, parent and child tags, counts, 💦, your reading,
    *Continue*, favorite, rows of its images, performers and studios (*See all* opens the Images
    view, or the Performers or Studios list with that tag), and its galleries.
  - Tag links on gallery, image, studio and performer pages and on the Dashboard now open the tag's
    page (they listed galleries or images with it).
  - Studios and Performers have a **Tag** filter: only those with that tag in Stash.
- **Copying tags up: more never-copy lists.** Performers have their own never-copy lists, apart
  from galleries' and studios' (a tag like *Animated* or *AI Generated* fits a studio but not a
  character); list a tag in both to leave it out everywhere. Each target also gets a second list
  whose tags are left out with their child tags and theirs in turn, from the tag hierarchy.
  - **Upgrading:** the performers' lists start as copies of your current lists, so nothing changes
    until you edit them.
- **Copying tags up: take off never-copy tags** (a Settings option, off by default). Copy jobs also
  take off tags on the never-copy lists that earlier copy jobs added, such as after you add a tag to
  a list; tags put on by hand or in Stash stay. A dry run shows them, and *Undo job* puts them back.

### Changed

- **A much smaller database.** Saved predictions are stored compactly (each tag as a number with its
  score, exactly as the model gave it) and job plans are compressed, and the two biggest tables no
  longer take a mostly empty extra page for most of their rows. On a library with 630,000 analysed
  images the database went from 5.3 GB to 0.9 GB.
  - **Upgrading:** an existing database is converted once, automatically, the first time the new
    version starts (about two minutes for that library). Every page shows its progress meanwhile.
    It's built as a new file beside the old one and checked before it replaces it; if it can't be
    finished (a full disk, say), the old database is kept as it was and keeps working, and it's
    tried again at the next start.
  - **Note:** once converted, the database can't be opened by v0.7.0 or earlier. Backups made
    before it can still be restored (and are converted at the next start).
- **Similar images and galleries: a leaner index.** It's built a block at a time from files on disk
  rather than all in memory, so a big library needs more time rather than more memory (on a library
  with 660,000 indexed images, the build's peak went from about 860 MB to about 200 MB), and it's
  read from disk as it's needed instead of being held in memory whole (about 45 MB instead of
  230 MB). It's kept in `data/similar-index/`; an index saved by an earlier version is used until
  the new one is built, a minute after start, and then removed. The lists are unchanged.

## [0.7.0] - 2026-12-17

### Added

- **Gallery studios** (new top-bar page, after *Duplicates*): galleries without a studio, grouped by
  a suggested studio with the evidence for each: a folder named after a studio, the studio most
  galleries in the same folder have, the studio most of its images have, or the circle or artist
  in its name. Suggestions follow what your galleries that already have a studio show (whether
  folders carry studio names, and whether studios follow the circle or the artist), and new studios
  are suggested too, with an editable name. **Assign** (also on their images without a studio),
  **Not this** (remembered), and **Undo**. A gallery without a studio shows the suggestion on its
  page, to **Set** or turn down. **Copy studios down to images** gives images with no studio their
  gallery's, in the background, with Stop and Undo; images are written in batches sized to how fast
  Stash keeps up, so a slow Stash doesn't stop it.
- **Automatic jobs** (*Batch jobs* page): keep new images tagged. The app checks Stash for images
  added since it was turned on (every 15 minutes by default) and, once a scan has stopped adding
  images for 10 minutes, tags them in an auto-apply + review job of their own, marked
  **Automatic**, with the model in Settings and the batch rules' defaults. When it's done, a gallery
  job copies tags up to those images' galleries. Optional **Hours**: jobs only start between those
  times, and a running one is paused outside them. No new automatic job starts while one is
  unfinished. The Dashboard shows how it's going, with **Pause** (resuming catches up on what was
  added meanwhile).

- **Copy tags to studios / performers** (*Batch jobs* page): like *Copy tags to galleries*, a job
  gives each studio (or performer) the tags on at least 50% of its tagged images, once it has 50
  tagged images, or 50% of its images tagged when that's fewer (a random 2,000 are counted when
  there are more). Dry run, Undo, and the studios or performers of one image job's images. Only
  adds; the never-copy list is the galleries' one. Defaults under *Settings → Copying tags up*.
  A studio's or performer's page shows **From its images** with **Add these**.
- **Library Dashboard**:
  - **💦**: O counts added in the range (compared with the period before) and per hour read, a
    💦 per day chart, your library's total, and the galleries, studios and performers with the
    most, plus the galleries with the most per page. Stash doesn't date O counts for images, so the
    app logs them from now on: presses in the reader as they happen, and changes made in Stash
    every 15 minutes. Shown when the O counter is on.
  - **Most read tags**, with each tag's picture (or a gallery cover).
  - **Starting and finishing**: galleries started and finished, how many in one sitting, and the
    typical time from first opening to the last page.
- **Favorite pages**: a ♡ on each page of a gallery's page, and next to the rating in the reader,
  adds or removes the image's *Favorite* tag in Stash.
- **Read time** order on the Galleries, Studios and Performers lists (and a studio's or performer's
  galleries): by the time you've spent reading a gallery, or a studio's or performer's galleries
  together, with the time on each card. Only what you've read is listed.
- **Backup** (*Settings → Backup*): back up the app's settings and database as one .zip in a backup
  folder (in the background), then download, restore or delete it, or restore from a file. A restore
  checks the file, waits for running batch jobs, and backs up what it replaces first. Optional
  automatic backups every 6 hours, day or week, keeping the newest few. Backups include the Stash
  API key. **Back up Stash's database** asks Stash to save its own backup.
- **Images** in the Library (top bar): every image in Stash, on a fresh random set each visit or in
  order of added, path, rating, date or 💦. Filter by tags as chips (**+** must have, **−** must not
  have, all or any of the + tags), title or path, studio, performer, rating, ♥ favorites and 💦.
  Click an image to view it over the list: ← / → through the results, rating, ♥ and 💦, a link to
  read its gallery from that page, and a size menu (Fit height by default, Fit width, Fit screen,
  Actual size). Each thumbnail's ↗ goes to the image's own page.
- **An image's own page** (`/library/image/{id}`): the picture with its rating, ♥ and 💦, the
  galleries it's in (**Read from here** opens the reader at its page), its details, and its
  performers and tags. The model runs when the page opens, with the model and thresholds shown;
  suggestions and hand-added tags or performers are saved to Stash as on the Tagging page.
- **Similar images and galleries**, in two lists: **Same characters and series** and **Similar
  content**. From each image's tags and performers in Stash (however they got there) and the model's
  stored tag scores, as one: a model tag counts as the Stash tag it matches, and a character as its
  performer. A gallery counts its pages and its own tags and performers. Rare tags count for more;
  the marker tag, Favorite, ratings and very common tags don't count. Shown on an image's page
  (with **See all ›**), a gallery's page, in the viewer (**Similar**, opening Images in a "like this
  image" mode) and at the end of a gallery in the reader (**Read next**). An image's own gallery is
  left out of its similar images. The index is built in the background (a few minutes the first
  time) and rebuilt daily when something changed.
- **Missing tags: Create all missing**: creates everything still missing in the list as it's
  filtered (job, kind and name), so the ones that shouldn't be created can be hidden or aliased first
  and the rest created in one go. It runs in the background, one at a time (tags with their Danbooru
  description, as with **Create**), with progress and **Stop**, and goes on if you leave the page.

### Changed

- **The Library is the home page.** The top bar has the Library's Dashboard, Galleries, Studios and
  Performers, and a **Tools** menu with the tagging and tidying pages. The old Dashboard is
  *Tools → Overview* (at `/tools`).
- The *Image tags · most used* list on studio and performer pages is gone: **From its images**
  replaces it. Settings' *Gallery tags* section is now *Copying tags up*.

### Fixed

- A gallery's **Tag these images** opened Tagging with an unquoted path, so Stash's search matched
  images whose paths shared any of its words (and other galleries whose paths only start the
  same). The path is now quoted and ends in a separator, so only that gallery's images are listed.

## [0.6.0] - 2026-12-16

### Added

- **Gallery tags**: copy the tags and performers most of a gallery's images share up to the gallery,
  so the Library's tag filter finds galleries by what's in them. A tag goes on a gallery when it's
  on at least 50% of its tagged images, once at least 50% of its images (and 5) are tagged. The
  marker tag, *Favorite* and a "never copy to galleries" list are left out; the list and the
  defaults are under the new *Settings → Gallery tags*. Only adds.
  - **Batch jobs**: a second kind of job, **Copy tags to galleries**, over every gallery holding
    tagged images (optionally by search, studio or performer) or the galleries of one image job's
    images. Dry run, pause and resume, retry and undo as for image jobs. A finished image job offers
    **Update galleries…**.
  - **A gallery's page**: **From its images** shows what the rule would add, with each tag's share,
    and **Add these** (with Undo).
- **Library: tagging work waiting**: a filter on the Galleries tab (and on studio and performer
  pages) for galleries with **Images to review** (in a writing job's review queue) or **Gallery tags
  to add** (as of each gallery's last check by a gallery job or its page). A gallery's page shows
  how many of its images wait for review, and **Review them** opens the review queue with just those.
- **Reader: rating and O**: the footer rates the page on screen (by the *Settings → Library*
  ratings choice) and adds an **O** to it in Stash, with Undo; with two pages, their numbers pick
  which one (shown as 💦, as in Stash). *Settings → Library → O counter* turns the O off everywhere
  in the app, for a purely SFW setup.
- **Library: O counts**: a gallery's page shows its 💦 total and a badge on each page with any;
  gallery covers (Galleries tab, studio and performer pages, Library Dashboard) show their total;
  studio and performer pages show Stash's own total. Galleries can be sorted by **💦 O count**. All of
  it hidden when the O counter is off.
- **Reader: help**: a **?** in the reader's top bar (and the <kbd>?</kbd> key) opens the help on the
  reader's topic, now in sections: page turn direction, layout, scaling, keyboard and on-screen
  controls.

### Fixed

- **Tagging**: the image list no longer creeps a few pixels with each selection; it scrolls only to
  bring the selected image into view.
- **Reader**: *Fit width* no longer squeezes or stretches pages to the screen's height; taller pages
  scroll and shorter ones are centred.

## [0.5.0] - 2026-12-16

### Added

- **Library** (*Library* in the top bar): browse your Stash galleries and read them in the app.
  - **Galleries**: search and filter by studio, performer, tag, rating, favorites and reading
    status, with **✕ Clear** to reset the filters. **☑ Select** picks several covers to mark read or
    unread together. Untitled galleries are named from their file (`(C84) [Circle] Title (Series)`
    is *Title*). Covers can be resized.
  - **Studios** and **Performers** tabs, each with its own page: details, **Continue**, rating and
    favorite, the tags most used on its images, its galleries, and for a studio the characters most
    often in them.
  - **A gallery's page**: **Read** or **Continue**, **Start over**, **Read incognito** (nothing
    saved), **Mark as read** / **Mark unread**, rating, favorite and *Organized*, and its pages.
  - **Favorites** (♥): a studio's or performer's own favorite in Stash, and a *Favorite* tag on galleries.
  - **Dashboard**: **Continue reading** (× takes one off until it's read again; ones unread for 60
    days drop off), **Recently finished**, and **reading statistics** for 7 days to all time (time
    and pages read, galleries finished, days read and streak, the most read studios and performers,
    the most reread galleries). Each section, and the whole tab, can be hidden in *Settings →
    Library dashboard*.
- **Reader**: one or two pages at a time, left to right or right to left (manga), or **webtoon**
  (one vertical strip); fitted to the height or width, or at actual size. Click the sides to turn
  pages and the middle (or C) for the controls; a notice at either end, and turning again goes back.
  Clips have their own controls (play/pause with Space, sound with M, volume). Defaults are under
  *Settings → Reader*, and each gallery can keep its own. Your place in each gallery and each
  sitting's pages and time are kept in the app's database; rereads keep your place and count reads.
- **Help**: **?** in the top bar (or the ? key) explains the page you're on.

### Changed

- **Ratings** moved to *Settings → Library* and apply everywhere: the Tagging page and the Library.
- The README is much shorter: how each page works is in the app's **?** help.
- Missing tags: after creating, aliasing or hiding an entry the list stays where it was (the entry
  drops out and the ones below move up) instead of jumping back to the top. The selection buttons and
  a second pager sit in a header that stays at the top while scrolling, with the column headings
  just under it.
- Tagging: the galleries under an image's title open the gallery's page in the Library (in a new
  tab) instead of the gallery in Stash.

### Fixed

- The review queue and the Missing tags page were slow with a large queue (20–30 seconds with a few
  hundred thousand queued images; now well under 2). The first start after upgrading indexes the
  queue's missing tags once, which takes a few seconds on a large queue.
- The app could lose its connection to Stash after viewing video clips: each clip the browser gave up
  on partway (turning the page, or seeking) left a connection to Stash open, and after 100 of them
  every request to Stash waited until the app was restarted. Abandoned clips now close their
  connection, and pictures are fetched whole.

## [0.4.0] - 2026-12-15

### Added

- **Dashboard** (the new homepage): tagging progress over the whole library, counted as images with
  at least one tag, marked organized, or with the marker tag; what's waiting on each page (review
  queue, missing tags, tag details, tag hierarchy, duplicates, accuracy); and the batch jobs, with a
  running one's progress.

### Changed

- The Tagging page moved from `/` to `/tagging`. Old links (`/?mode=review&job=5`, `/?image=12`)
  still lead there.
- Missing tags: example images open in the review queue in a new tab, and pausing the mouse on one
  shows a larger preview (clips play muted).
- Settings are a page of their own (`/settings`, **⚙ Settings** in the navigation bar) instead of a
  window on the Tagging page, grouped into sections, with the Stash connection status shown and a
  warning before leaving with unsaved changes.
- Tagging: under the image's title, its folder (hover for the full path, click to copy) and the
  galleries it's in, each linking to the gallery in Stash.

## [0.3.0] - 2026-12-15

### Added

- **Tag hierarchy** page (`/hierarchy`): suggests parent tags from Danbooru's tag implications
  (*Cat Ears* under *Animal Ears*), grouped by parent, to apply one group at a time. Missing parents
  can be created with their Danbooru description, and placed under your own tags. Links are only
  added, never removed, and never make loops. Danbooru is asked once per tag; the answers are saved
  and refreshed after a month.
- Tag hierarchy **From tag groups**: organizes tags into categories from Danbooru's tag groups
  (*Hair styles* › *Ponytails* › *Side Ponytail*), one group at a time, with a preview of the result.
  Which of your tags a group or heading maps to is kept in Stash, as a `tag group:…` alias on it.
- Setting to put new tags the app creates under their tag group's mapped parent tag (off by default).
- **Duplicates** page (`/duplicates`): finds tags and performers that are probably the same (Danbooru
  renames, spelling, singular/plural; name order and missing series for performers) and merges them
  one group at a time with Stash's own merge. The app keeps what Stash's merge drops: merged names as
  aliases, a merged tag's parents and children, and the chosen description and image. Every merge is
  logged with what each entry looked like before.
- New tags aren't created as duplicates: a model tag matches your tag under another Danbooru name
  (*braids* finds *Braid*), and a performer is found with the name the other way round.

### Changed

- Every page has the same navigation bar: the pages in one order (Tagging, Batch jobs · Missing tags,
  Accuracy · Tag details, Tag hierarchy, Duplicates), the current one highlighted, and Settings. A dot on Batch
  jobs shows when a job is running. Each page's own status and actions are in a row below it.

### Fixed

- After an update, a browser could keep using an old copy of a page's script with the new page and
  show errors such as "Can't reach Stash: Cannot set properties of null". Pages, scripts and styles
  are now checked for a newer copy every time (unchanged ones still load from the browser's cache).

## [0.2.0] - 2026-12-15

A new Tag details page, and simpler updating.

### Added

- `run.ps1 -Update` updates the app and starts it: with `git pull` in a git clone, or by unpacking
  the latest release over a downloaded copy. Settings, the database and models are kept.
- **Tag details** page (`/details`): fills in missing descriptions and images of tags and
  performers, one at a time with keyboard shortcuts, or many at once with Auto-fill (after a
  preview). Descriptions come from the Danbooru wiki (performers only once Danbooru confirms the
  character, following renamed tags); images from your own library, by highest model confidence or
  at random with a shuffle, shown as they'll be cropped. Existing descriptions and images are never
  replaced.

### Changed

- `run.ps1` installs the requirements again whenever they change, e.g. after an update (it used to
  install them only when it first created `.venv`).
- `docker-compose.yml` and `docker-compose.gpu.yml` use the published images, so Docker users
  update with `docker compose pull` and don't need to build. Building from the code is still a
  commented-out option.

## [0.1.0] - 2026-12-15

First public release. Needs Python 3.10 or newer; tested with Stash v0.32 (see the README's
*Requirements*).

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
- *Blur all images*: an NSFW filter that blurs every image and video in the app, e.g. for
  screenshots. Off by default.
- Image ratings (5 stars, 10 stars or a decimal), a marker tag added to every saved image, a
  *Never suggest* list, and an option to mark images organized.
- Tag several images at once (Ctrl+click and Shift+click): shared suggestions ranked by their lowest
  confidence, and saving adds to each image's tags rather than replacing them.
- Image clips (mp4/webm) play as video and are tagged from their thumbnail, or from a frame taken
  with ffmpeg.
- The image list: untagged, not organized, without the marker tag, all, or a batch job's review
  queue. Search by path or title, a Stash library folder picker, sort with a direction toggle,
  30/60/100 images a page and a page jump. The filters are remembered. *Random* order keeps the
  same shuffle across pages and visits; 🔀 shuffles again.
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
- Docker: a `Dockerfile` (CPU, or NVIDIA GPU with `REQUIREMENTS=requirements-gpu.txt`),
  `docker-compose.yml` and a `docker-compose.gpu.yml` overlay. The app is published on 127.0.0.1
  only, keeps its settings and database in a `/data` volume and models in `/models`, and runs as
  an unprivileged user (`PUID` / `PGID`, default 1000). ffmpeg is included.
- Ready-made Docker images (CPU and GPU) on the GitHub Container Registry, published by a GitHub
  Actions workflow that runs the tests first.
- `STASH_URL`, `STASH_API_KEY` and `STASH_PUBLIC_URL` environment variables override the settings
  file; the Settings page shows them as fixed, and they're never written into it.
- *Stash address for links* setting (`STASH_PUBLIC_URL`): where the browser opens Stash, for when
  the app reaches it at an address the browser can't, as in Docker.
- The app's version is shown in the tagging page's header.
- Dependencies are capped below their next major versions.
- An app icon (a blue tag with a #): the favicon and header logo on every page, and an icon for
  iPhone and iPad home-screen bookmarks.
- A test suite (pytest) that needs no Stash, models, GPU or network, run with `test.ps1`, and on
  GitHub for every push (Python 3.10 and 3.14, Linux and Windows).
- MIT license. README with screenshots (taken with `tools/screenshots.mjs`, which blurs images and
  names), troubleshooting, and sections on privacy (what's sent to Hugging Face and Danbooru), backups, the app's
  own database, and the models' sources and licenses.

[Unreleased]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.13.0...HEAD
[0.13.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/WeedLordVegeta420/Stash-BooruTagger/releases/tag/v0.1.0
