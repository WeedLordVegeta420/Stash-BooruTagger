"use strict";
// A studio's or performer's page: its picture and details, your reading of its galleries, rating
// and favorite (saved in Stash) and, for a studio, the characters most often in its galleries.
// Its galleries below are the Library's own grid (library.js, limited to this one).

(() => {
  const kind = document.body.dataset.fixed;
  const id = decodeURIComponent(location.pathname.split("/").pop());
  const plural = `${kind}s`;
  let person, settings;

  const tagLink = (t) => `/library/tag/${t.id}`;
  const IMAGES_SHOWN = 12;
  const imagesLink = (p) => `/library/images?${new URLSearchParams({ [kind]: p.id, [`${kind}_name`]: p.name })}`;

  function render() {
    const p = person;
    const name = p.disambiguation ? `${p.name} (${p.disambiguation})` : p.name;
    document.title = `${name} · Library · Stash BooruTagger`;
    $("title").textContent = name;
    $("name").textContent = name;
    $("picture").replaceChildren(p.picture
      ? el("img", { src: p.picture, alt: "" })
      : p.stand_in ? el("img", { src: imageUrl(p.stand_in, "thumbnail"), alt: "", title: "No picture of its own: the cover of its first gallery" })
        : el("span", { class: "muted" }, "No picture"));
    $("labels").replaceChildren(...p.aliases.map((a) => el("span", { class: "gal-label", title: "Also known as" }, a)));

    const fact = (term, ...value) => value.flat().some(Boolean) ? [el("dt", {}, term), el("dd", {}, ...value)] : [];
    const list = (items, link) => items.map((it, i) => [i ? ", " : "", el("a", { href: link(it) }, it.name)]);
    $("facts").replaceChildren(
      ...fact("Parent studio", p.parent ? el("a", { href: `/library/studio/${p.parent.id}` }, p.parent.name) : null),
      ...fact("Sub-studios", list(p.children || [], (c) => `/library/studio/${c.id}`)),
      ...fact("Gender", GENDERS[p.gender] || null),
      ...fact("Born", p.birthdate || null),
      ...fact("Country", p.country || null),
      ...fact("Hair", p.hair_color || null),
      ...fact("Eyes", p.eye_color || null),
      ...fact("Height", p.height_cm ? `${p.height_cm} cm` : null),
      ...fact("Galleries", fmt(p.galleries)),
      ...fact("Images", p.images ? el("a", { href: imagesLink(p) }, fmt(p.images)) : null),
      ...("o" in p ? fact(el("span", { title: `O count: Stash's total for images with this ${kind}` }, "💦"), fmt(p.o)) : []),
      ...fact("Reading", peopleReadingText(p.reading, p.galleries)),
      ...fact("Tags", list(p.tags, tagLink)),
      ...fact("Links", p.urls.map((u, i) => [i ? ", " : "", el("a", { href: u, target: "_blank", rel: "noopener" }, u.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))])));
    $("details").hidden = !p.details;
    $("details").textContent = p.details || "";

    const c = p.continue;
    $("continue-row").hidden = !c;
    if (c) {
      $("continue").href = `/read/${c.id}?page=${c.position + 1}`;
      $("continue").textContent = `Continue · ${c.name} · page ${fmt(c.position + 1)} of ${fmt(c.pages)}`;
      $("continue").title = "The gallery of theirs you were reading last";
    }

    ratingControl($("ent-rating"), { value: p.rating100, system: settings.rating_system,
      onChange: (v) => edit(v == null ? { clear_rating: true } : { rating100: v }) });
    autoRatingNote($("ent-rating"), kind, id, p.rating100);
    $("ent-favorite").checked = p.favorite;
    $("stash").href = `${settings.stash_public_url || settings.stash_url}/${plural}/${id}`;

    const chars = p.characters || [];
    $("characters-section").hidden = !chars.length;
    $("characters").replaceChildren(...chars.map((ch) => personCard(ch, { ratingSystem: settings.rating_system,
      extra: `in ${fmt(ch.here)} of ${fmt(p.galleries)} ${p.galleries === 1 ? "gallery" : "galleries"}` })));
    $("top").hidden = false;
  }

  const GENDERS = { MALE: "Male", FEMALE: "Female", TRANSGENDER_MALE: "Transgender male",
    TRANSGENDER_FEMALE: "Transgender female", INTERSEX: "Intersex", NON_BINARY: "Non-binary" };

  // ✎ Edit: the fields Stash has that this page shows, saved together (library-common.js).
  function startEdit() {
    const p = person;
    const common = [
      { key: "name", label: "Name", type: "name", value: p.name },
      ...(kind === "performer" ? [{ key: "disambiguation", label: "Disambiguation", type: "line", value: p.disambiguation,
                                    placeholder: "To tell apart performers with the same name" }] : []),
      { key: "aliases", label: "Aliases", type: "names", value: p.aliases, add: "+ Add an alias" },
      ...(kind === "studio" ? [{ key: "parent", label: "Parent studio", type: "entries", kind: "studio", single: true,
                                 search: "/api/studios/search", value: p.parent ? [p.parent] : [] }] : []),
      ...(kind === "performer" ? [
        { key: "gender", label: "Gender", type: "select", value: p.gender,
          options: [["", "—"], ...Object.entries(GENDERS)] },
        { key: "birthdate", label: "Birthdate", type: "date", value: p.birthdate },
        { key: "country", label: "Country", type: "line", value: p.country },
        { key: "hair_color", label: "Hair color", type: "line", value: p.hair_color },
        { key: "eye_color", label: "Eye color", type: "line", value: p.eye_color },
        { key: "height_cm", label: "Height (cm)", type: "number", value: p.height_cm, min: 30, max: 300 }] : []),
      { key: "tags", label: "Tags", type: "entries", kind: "tag", search: "/api/tags/search", value: p.tags },
      { key: "urls", label: "Links", type: "urls", value: p.urls, add: "+ Add a link" },
      { key: "details", label: "Details", type: "text", value: p.details },
      { key: "picture", label: "Picture", type: "picture" },
    ];
    entityEditor({ form: $("edit-form"), view: $("view"), picture: $("picture"), fields: common,
      save: (body) => api(`/api/library/${kind}/${id}/edit`, { method: "POST", body }),
      done: (r) => { const before = person.tags; person = r; render(); loadFromImages(); offerNeverCopy(plural, before, r.tags, loadFromImages); } });
  }

  async function edit(body) {
    try {
      person = await api(`/api/library/${kind}/${id}`, { method: "POST", body });
      render();
      toast("Saved in Stash");
    } catch (e) { toast(e.message, true); }
  }

  async function init() {
    $("back").href = `/library/${plural}`;
    $("back").textContent = kind === "studio" ? "← Studios" : "← Performers";
    settings = await loadSettings().catch(() => ({}));
    try {
      person = await api(`/api/library/${kind}/${id}`);
    } catch (e) {
      $("galleries").hidden = true;
      $("error").textContent = e.message;
      $("error").hidden = false;
      return;
    }
    render();
    $("ent-favorite").onchange = () => edit({ favorite: $("ent-favorite").checked });
    $("edit").onclick = startEdit;
    if (kind === "performer") {
      $("delete").hidden = false;
      $("delete").title = "Delete this performer in Stash, and keep it out of tagging";
      $("delete").onclick = () => deleteAndHide("performer", id, "/library/performers");
      $("merge").hidden = false;
      $("merge").title = "Merge other performers into this one, or this one into another";
      $("merge").onclick = () => mergeDialog("performer", { id, name: person.name, disambiguation: person.disambiguation || "" });
    }
    $("edit").title = `Change its name, aliases, ${kind === "studio" ? "parent studio" : "gender, birthdate and more"}, tags, links, details or picture`;
    loadFromImages();
    loadImages();
  }

  // A row of its images, a random handful (the Images view has them all), as on a tag's page.
  async function loadImages() {
    $("images-section").hidden = !person.images;
    if (!person.images) return;
    $("images-count").textContent = `(${fmt(person.images)})`;
    $("images-all").href = imagesLink(person);
    let r;
    try {
      r = await api(`/api/library/images?${new URLSearchParams({ [kind]: person.id, sort: "random",
        seed: Math.floor(Math.random() * 1e6), per_page: 60 })}`);
    } catch (e) {
      $("images").replaceChildren(el("p", { class: "muted small" }, e.message));
      return;
    }
    $("images").replaceChildren(...r.items.slice(0, IMAGES_SHOWN).map((it) =>
      el("a", { class: "sim-img", href: `/library/image/${it.id}`, title: it.title },
        el("img", { src: imageUrl(it.id, "thumbnail"), alt: "", loading: "lazy" }),
        it.clip ? el("span", { class: "img-clip" }, "▶") : null)));
  }

  // "From its images": the tags the studio/performer tag rule would add (Settings → Copying tags
  // up), with Add these (Undo in the toast). Loaded after the rest: a big studio's take a moment.
  async function loadFromImages() {
    let p;
    try {
      p = await api(`/api/library/${kind}/${id}/image-tags`);
    } catch { return; }
    $("from-images").hidden = !p.tagged; // nothing tagged yet: nothing to say
    if (!p.tagged) return;
    const share = (x) => `${Math.round(x.share * 100)}%`;
    const of = p.sampled ? `a sample of ${fmt(p.counted)} of its ${fmt(p.tagged)} tagged images` : `its ${fmt(p.tagged)} tagged images`;
    $("from-note").textContent = p.few
      ? `Too few of its images are tagged yet: ${fmt(p.tagged)} of ${fmt(p.images)} (needs ${fmt(p.needed)}).`
      : p.tags.length ? `On at least ${p.rules.tag_pct}% of ${of}:`
      : "Its images' common tags are on it already.";
    $("from-chips").replaceChildren(...p.tags.map((x) => el("span", {
      class: "chip added", title: `On ${share(x)} of ${of}`,
    }, `${x.name} ${share(x)}`)));
    $("from-chips").hidden = !p.tags.length;
    $("from-add").hidden = !p.tags.length;
    $("from-add").onclick = async () => {
      const ids = p.tags.map((t) => t.id);
      const send = async (remove) => {
        person = await api(`/api/library/${kind}/${id}/image-tags`, { method: "POST", body: { tag_ids: ids, remove } });
        render();
        loadFromImages();
      };
      try { await send(false); } catch (e) { toast(e.message, true); return; }
      toast(`Added ${ids.length} tag${ids.length === 1 ? "" : "s"}`, false, { label: "Undo", run: () => send(true).catch((e) => toast(e.message, true)) });
    };
  }

  init().catch((e) => toast(e.message, true));
})();
