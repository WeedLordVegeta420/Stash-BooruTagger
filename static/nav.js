"use strict";
// The navigation bar at the top of every page: the app's name and version, its pages in one fixed
// order (the current one highlighted), and Settings. Include it as the first thing in <body>: it's
// inserted right where this script is, before the page's own script runs.
(() => {
  const PAGES = [
    // Tag images
    { path: "/", label: "Tagging", title: "Tag images one at a time" },
    { path: "/batch", label: "Batch jobs", title: "Tag many images automatically" },
    // Fix what held tagging up
    { path: "/missing", label: "Missing tags", title: "Tags and performers the model wanted that aren't in Stash" },
    { path: "/accuracy", label: "Accuracy", title: "What you keep or drop, and per-tag thresholds" },
    // Organise Stash itself
    { path: "/details", label: "Tag details", title: "Add descriptions and images to tags and performers" },
    { path: "/hierarchy", label: "Tag hierarchy", title: "Parent tags suggested from Danbooru" },
    { path: "/duplicates", label: "Duplicates", title: "Find and merge tags and performers that are the same" },
  ];
  const GROUP_STARTS = new Set(["/missing", "/details"]); // a little gap before each group
  const here = location.pathname.replace(/\/+$/, "") || "/";
  const onTagging = here === "/";

  const el = (tag, attrs = {}, ...children) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v);
    e.append(...children);
    return e;
  };

  const brand = el("a", { class: "nav-brand", href: "/", title: "Tagging" },
    el("img", { class: "brand-icon", src: "/static/favicon.svg", alt: "", width: 20, height: 20 }),
    "Stash BooruTagger", el("span", { class: "app-version", id: "nav-version" }));
  const links = PAGES.map((p) => el("a", {
    id: "nav-" + (p.path.slice(1) || "tagging"),
    class: ["nav-link", p.path === here && "active", GROUP_STARTS.has(p.path) && "group-start"].filter(Boolean).join(" "),
    href: p.path, title: p.title, "aria-current": p.path === here ? "page" : null,
  }, p.label));
  // Settings live in a window on the Tagging page (app.js opens it); elsewhere this goes there.
  const settings = onTagging
    ? el("button", { id: "open-settings", type: "button", class: "nav-settings", title: "Settings" }, "⚙ Settings")
    : el("a", { class: "nav-settings button", href: "/?settings=1", title: "Settings (on the Tagging page)" }, "⚙ Settings");
  const nav = el("nav", { class: "app-nav", "aria-label": "Pages" }, brand, el("div", { class: "nav-links" }, ...links),
    el("div", { class: "spacer" }), settings);
  document.currentScript.replaceWith(nav);

  // The version, and a dot on Batch jobs while one is running (checked now and then).
  const batch = document.getElementById("nav-batch");
  async function refresh() {
    try {
      const r = await fetch("/api/app");
      if (!r.ok) return;
      const info = await r.json();
      document.getElementById("nav-version").textContent = `v${info.version}`;
      batch.classList.toggle("running", info.running_jobs > 0);
      batch.title = info.running_jobs > 0
        ? `${info.running_jobs} batch job${info.running_jobs === 1 ? "" : "s"} running` : PAGES[1].title;
    } catch { /* the page shows its own connection errors */ }
  }
  refresh();
  setInterval(refresh, 15000);
})();
