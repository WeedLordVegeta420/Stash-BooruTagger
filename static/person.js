"use strict";
// A studio's or performer's page: its picture and details, your reading of its galleries, rating
// and favorite (saved in Stash) and, for a studio, the characters most often in its galleries.
// Its galleries below are the Library's own grid (library.js, limited to this one).

(() => {
  const kind = document.body.dataset.fixed;
  const id = decodeURIComponent(location.pathname.split("/").pop());
  const plural = `${kind}s`;
  let person, settings;

  const tagLink = (t) => `/library?${new URLSearchParams({ tag: t.id, tag_name: t.name })}`;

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
      ...fact("Galleries", fmt(p.galleries)),
      ...fact("Images", fmt(p.images)),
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
    $("ent-favorite").checked = p.favorite;
    $("stash").href = `${settings.stash_public_url || settings.stash_url}/${plural}/${id}`;

    const chars = p.characters || [];
    $("characters-section").hidden = !chars.length;
    $("characters").replaceChildren(...chars.map((ch) => personCard(ch, {
      extra: `in ${fmt(ch.here)} of ${fmt(p.galleries)} ${p.galleries === 1 ? "gallery" : "galleries"}` })));
    $("top").hidden = false;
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
    loadTags();
  }

  // The tags on most of its tagged images (loaded after the rest: a big studio's take a moment).
  async function loadTags() {
    let d;
    try {
      d = await api(`/api/library/${kind}/${id}/tags`);
    } catch { return; }
    if (!d.tags.length) return;
    const pct = (s) => (s >= 0.995 ? "100%" : s >= 0.01 ? `${Math.round(s * 100)}%` : "< 1%");
    $("tags-note").textContent = d.counted < d.tagged
      ? `most used · a sample of ${fmt(d.counted)} of ${fmt(d.tagged)} tagged images (of ${fmt(d.images)})`
      : `most used · ${fmt(d.tagged)} tagged ${d.tagged === 1 ? "image" : "images"}${d.tagged < d.images ? ` of ${fmt(d.images)}` : ""}`;
    $("top-tags").replaceChildren(...d.tags.map((t) => el("span", { class: "person-tag",
      title: `On ${fmt(t.count)} of ${fmt(d.counted)} ${d.counted < d.tagged ? "sampled " : ""}tagged images` },
      t.name, el("span", { class: "muted small" }, pct(t.share)))));
    $("tags-section").hidden = false;
  }

  init().catch((e) => toast(e.message, true));
})();
