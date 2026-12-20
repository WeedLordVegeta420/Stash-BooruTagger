"use strict";
// A tag's page: its picture, aliases, description, parent and child tags, your reading of its
// galleries, 💦 and favorite (saved in Stash), rows of its images, performers and studios (See all
// opens the Images view or the list with this tag), and its galleries below: the Library's own grid
// (library.js, limited to this tag).

(() => {
  const id = decodeURIComponent(location.pathname.split("/").pop());
  const IMAGES_SHOWN = 12;
  let tag, settings;

  const tagLink = (t) => `/library/tag/${t.id}`;
  const imagesLink = (t) => `/library/images?${new URLSearchParams({ tag: `${t.id}:${t.name}` })}`;
  const childrenLink = (t) => `/library/tags?${new URLSearchParams({ parent: t.id, parent_name: t.name, show: "all" })}`;

  function render() {
    const t = tag;
    document.title = `${t.name} · Library · Stash BooruTagger`;
    $("title").textContent = t.name;
    $("name").textContent = t.name;
    $("picture").replaceChildren(t.picture
      ? el("img", { src: t.picture, alt: "" })
      : t.stand_in ? el("img", { src: imageUrl(t.stand_in, "thumbnail"), alt: "",
        title: t.galleries ? "No picture of its own: the cover of its first gallery" : "No picture of its own: its first image" })
        : el("span", { class: "muted" }, "No picture"));
    $("labels").replaceChildren(...t.aliases.map((a) => el("span", { class: "gal-label", title: "Also known as" }, a)));

    const fact = (term, ...value) => value.flat().some(Boolean) ? [el("dt", {}, term), el("dd", {}, ...value)] : [];
    const list = (items, link) => items.map((it, i) => [i ? ", " : "", el("a", { href: link(it) }, it.name)]);
    $("facts").replaceChildren(
      ...fact("Parent tags", list(t.parents, tagLink)),
      ...fact("Child tags", list(t.child_tags, tagLink)),
      ...fact("Galleries", fmt(t.galleries)),
      ...fact("Images", t.images ? el("a", { href: imagesLink(t) }, fmt(t.images)) : null),
      ...("o" in t ? fact(el("span", { title: "O count: the 💦 of the images with this tag, added up" }, "💦"), fmt(t.o)) : []),
      ...fact("Reading", peopleReadingText(t.reading, t.galleries)));
    $("details").hidden = !t.description;
    $("details").textContent = t.description || "";

    const c = t.continue;
    $("continue-row").hidden = !c;
    if (c) {
      $("continue").href = `/read/${c.id}?page=${c.position + 1}`;
      $("continue").textContent = `Continue · ${c.name} · page ${fmt(c.position + 1)} of ${fmt(c.pages)}`;
      $("continue").title = "The gallery with this tag you were reading last";
    }
    $("ent-favorite").checked = t.favorite;
    $("list-children").hidden = !t.child_tags.length;
    $("list-children").href = childrenLink(t);
    $("stash").href = `${settings.stash_public_url || settings.stash_url}/tags/${id}`;
    $("galleries").hidden = !t.galleries; // (a tag only on loose images: nothing to list)
    $("top").hidden = false;
  }

  // A row of its images, a random handful (the Images view has them all).
  async function loadImages() {
    $("images-section").hidden = !tag.images;
    if (!tag.images) return;
    $("images-count").textContent = `(${fmt(tag.images)})`;
    $("images-all").href = imagesLink(tag);
    let r;
    try {
      r = await api(`/api/library/images?${new URLSearchParams({ tag: `${tag.id}:${tag.name}`, sort: "random",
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

  // A row of the performers (or studios) with this tag in Stash, those in most galleries first.
  async function loadPeople(plural) {
    const one = plural.slice(0, -1);
    const listLink = `/library/${plural}?${new URLSearchParams({ tag: tag.id, tag_name: tag.name, empty: "true" })}`;
    let r;
    try {
      r = await api(`/api/library/${plural}?${new URLSearchParams({ tag: tag.id, empty: "true", sort: "galleries",
        direction: "desc", per_page: 30 })}`);
    } catch { return; }
    $(`${plural}-section`).hidden = !r.count;
    if (!r.count) return;
    $(`${plural}-count`).textContent = `(${fmt(r.count)})`;
    $(`${plural}-all`).href = listLink;
    $(plural).replaceChildren(...r.items.slice(0, IMAGES_SHOWN).map((p) => {
      const name = p.disambiguation ? `${p.name} (${p.disambiguation})` : p.name;
      const pic = p.picture ? el("img", { src: p.picture, alt: "", loading: "lazy" })
        : p.stand_in ? el("img", { src: imageUrl(p.stand_in, "thumbnail"), alt: "", loading: "lazy" }) : null;
      return el("a", { class: "tag-ent", href: `/library/${one}/${p.id}`,
                       title: `${name}\n${fmt(p.galleries)} ${p.galleries === 1 ? "gallery" : "galleries"} · ${fmt(p.images)} images` },
        el("span", { class: "sim-img" }, pic || el("span", { class: "muted small tag-ent-none" }, "No picture")),
        el("span", { class: "tag-ent-name small" }, p.name)); // (the full name, with its disambiguation, on hover)
    }));
  }

  // ✎ Edit: name, aliases, description, parents, children and picture, saved together (library-common.js).
  function startEdit() {
    const t = tag;
    const entries = (key, label, value) => ({ key, label, type: "entries", kind: "tag", search: "/api/tags/search",
                                             value: value.map((x) => ({ id: x.id, name: x.name })) });
    entityEditor({ form: $("edit-form"), view: $("view"), picture: $("picture"), fields: [
      { key: "name", label: "Name", type: "name", value: t.name },
      { key: "aliases", label: "Aliases", type: "names", value: t.aliases, add: "+ Add an alias" },
      { key: "description", label: "Description", type: "text", value: t.description },
      entries("parents", "Parent tags", t.parents),
      entries("children", "Child tags", t.child_tags),
      { key: "picture", label: "Picture", type: "picture" },
    ], save: (body) => api(`/api/library/tag/${id}/edit`, { method: "POST", body }),
       done: (r) => { tag = r; render(); } });
  }

  async function edit(body) {
    try {
      tag = await api(`/api/library/tag/${id}`, { method: "POST", body });
      render();
      toast("Saved in Stash");
    } catch (e) { toast(e.message, true); }
  }

  async function init() {
    settings = await loadSettings().catch(() => ({}));
    try {
      tag = await api(`/api/library/tag/${id}`);
    } catch (e) {
      $("galleries").hidden = true;
      $("error").textContent = e.message;
      $("error").hidden = false;
      return;
    }
    render();
    $("ent-favorite").onchange = () => edit({ favorite: $("ent-favorite").checked });
    $("edit").onclick = startEdit;
    $("delete").hidden = false;
    $("delete").title = "Delete this tag in Stash, and keep it out of tagging";
    $("delete").onclick = () => deleteAndHide("tag", id, "/library/tags");
    $("merge").hidden = false;
    $("merge").title = "Merge other tags into this one, or this one into another";
    $("merge").onclick = () => mergeDialog("tag", { id, name: $("title").textContent });
    $("edit").title = "Change its name, aliases, description, parent and child tags, or picture";
    loadImages();
    loadPeople("performers");
    loadPeople("studios");
  }

  init().catch((e) => toast(e.message, true));
})();
