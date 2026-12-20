"use strict";
// The navigation bar at the top of every page: the app's name and version, the Library's tabs, a
// Tools menu with the tagging and tidying pages (the current one highlighted), help and Settings.
// Include it as the first thing in <body>: it's inserted right where this script is, before the
// page's own script runs.
(() => {
  // The Library first: its tabs are the bar's own links.
  const LIBRARY = [
    { path: "/library/dashboard", id: "dashboard", label: "Dashboard", title: "Your reading, 💦 and what to read next" },
    // (A gallery's page and the reader belong to Galleries.)
    { path: "/library", id: "galleries", label: "Galleries", title: "Browse and read your galleries", also: ["/library/gallery/", "/read/", "/library/series", "/library/collections", "/library/want"] },
    { path: "/library/images", id: "images", label: "Images", title: "Browse images from every gallery", also: ["/library/image/"] },
    { path: "/library/studios", id: "studios", label: "Studios", title: "Browse studios", also: ["/library/studio/"] },
    { path: "/library/performers", id: "performers", label: "Performers", title: "Browse performers", also: ["/library/performer/"] },
    { path: "/library/tags", id: "tags", label: "Tags", title: "Browse tags", also: ["/library/tag/"] },
  ];
  // Everything else, in the Tools menu, in groups.
  const TOOLS = [
    ["Tag images", [
      { path: "/tools", id: "tools-overview", label: "Overview", title: "Tagging progress, and what's waiting on the other tools" },
      { path: "/tagging", id: "tagging", label: "Tagging", title: "Tag images one at a time" },
      { path: "/batch", id: "batch", label: "Batch jobs", title: "Tag many images automatically" },
    ]],
    ["Fix what held tagging up", [
      { path: "/missing", id: "missing", label: "Missing tags", title: "Tags and performers the model wanted that aren't in Stash" },
      { path: "/accuracy", id: "accuracy", label: "Accuracy", title: "What you keep or drop, and per-tag thresholds" },
    ]],
    ["Organise Stash", [
      { path: "/details", id: "details", label: "Tag details", title: "Add descriptions and images to tags and performers" },
      { path: "/hierarchy", id: "hierarchy", label: "Tag hierarchy", title: "Parent tags suggested from Danbooru" },
      { path: "/duplicates", id: "duplicates", label: "Duplicates", title: "Find and merge tags and performers that are the same" },
      { path: "/gallery-studios", id: "gallery-studios", label: "Gallery studios", title: "Give galleries without a studio one, and their images their gallery's" },
      { path: "/series-suggestions", id: "series-suggestions", label: "Series suggestions", title: "Galleries that look like the parts of one story, to make into a series" },
    ]],
  ];
  const here = location.pathname.replace(/\/+$/, "") || "/";
  const isHere = (p) => p.path === here || (p.also || []).some((a) => here.startsWith(a));

  const el = (tag, attrs = {}, ...children) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v);
    e.append(...children);
    return e;
  };

  const brand = el("a", { class: "nav-brand", href: "/", title: "Home: the Library" },
    el("img", { class: "brand-icon", src: "/static/favicon.svg", alt: "", width: 20, height: 20 }),
    "Stash BooruTagger", el("span", { class: "app-version", id: "nav-version" }));
  const link = (p, cls) => el("a", {
    id: "nav-" + p.id, class: [cls, isHere(p) && "active"].filter(Boolean).join(" "),
    href: p.path, title: p.title, "aria-current": isHere(p) ? "page" : null,
  }, p.label);
  const links = LIBRARY.map((p) => link(p, "nav-link"));

  // The Tools menu: a button that shows the tool you're on, and the list under it.
  const tools = TOOLS.flatMap(([, list]) => list);
  const current = tools.find(isHere);
  const toolsButton = el("button", { id: "nav-tools", type: "button", class: ["nav-link nav-tools group-start", current && "active"].filter(Boolean).join(" "),
    "aria-haspopup": "true", "aria-expanded": "false", "aria-controls": "nav-tools-menu", title: "Tagging and tidying tools" },
    current ? `Tools: ${current.label}` : "Tools", el("span", { class: "nav-caret", "aria-hidden": "true" }, "▾"));
  const menu = el("div", { id: "nav-tools-menu", class: "nav-menu", hidden: true },
    ...TOOLS.map(([group, list]) => el("div", { class: "nav-menu-group", role: "group", "aria-label": group },
      el("div", { class: "nav-menu-h" }, group), ...list.map((p) => link(p, "nav-menu-item")))));
  const open = (on) => {
    menu.hidden = !on;
    if (on) { // (fixed, so the bar's scrolling row doesn't clip it)
      const r = toolsButton.getBoundingClientRect();
      menu.style.top = `${r.bottom}px`;
      menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - menu.offsetWidth - 8))}px`;
    }
    toolsButton.setAttribute("aria-expanded", String(on));
  };
  toolsButton.addEventListener("click", () => {
    open(menu.hidden);
    if (!menu.hidden) (menu.querySelector(".nav-menu-item.active") || menu.querySelector(".nav-menu-item")).focus();
  });
  document.addEventListener("click", (e) => { if (!menu.hidden && !e.target.closest(".nav-tools-wrap")) open(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) { e.stopPropagation(); open(false); toolsButton.focus(); }
  }, true);
  // Up and down move through the menu.
  menu.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = [...menu.querySelectorAll(".nav-menu-item")];
    const i = items.indexOf(document.activeElement);
    items[(i + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
  });
  const toolsWrap = el("div", { class: "nav-tools-wrap" }, toolsButton, menu);

  const settings = el("a", { id: "nav-settings", class: ["nav-settings button", here === "/settings" && "active"].filter(Boolean).join(" "),
    href: "/settings", title: "Settings", "aria-current": here === "/settings" ? "page" : null }, "⚙ Settings");
  // (static/help.js opens the help: any button with data-help, or the ? key.)
  const help = el("button", { id: "nav-help", class: "nav-help", type: "button", title: "Help for this page (?)",
    "aria-label": "Help", "aria-haspopup": "dialog", "data-help": true }, "?");
  const nav = el("nav", { class: "app-nav", "aria-label": "Pages" }, brand, el("div", { class: "nav-links" }, ...links, toolsWrap),
    el("div", { class: "spacer" }), help, settings);
  document.currentScript.replaceWith(nav);

  // The version, a dot on Tools and Batch jobs while a job is running (checked now and then), and
  // the Library Dashboard's link only while it's shown (Settings → Library).
  const batch = document.getElementById("nav-batch");
  async function refresh() {
    try {
      const r = await fetch("/api/app");
      if (!r.ok) return;
      const info = await r.json();
      document.getElementById("nav-version").textContent = `v${info.version}`;
      batch.classList.toggle("running", info.running_jobs > 0);
      toolsButton.classList.toggle("running", info.running_jobs > 0);
      document.getElementById("nav-dashboard").hidden = info.library_dashboard === false;
      batch.title = info.running_jobs > 0
        ? `${info.running_jobs} batch job${info.running_jobs === 1 ? "" : "s"} running` : tools.find((p) => p.id === "batch").title;
    } catch { /* the page shows its own connection errors */ }
  }
  refresh();
  setInterval(refresh, 15000);
})();
