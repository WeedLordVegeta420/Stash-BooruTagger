"use strict";
// The navigation bar at the top of every page: the app's name and version, its pages in one fixed
// order (the current one highlighted), and Settings. Include it as the first thing in <body>: it's
// inserted right where this script is, before the page's own script runs.
(() => {
  const PAGES = [
    { path: "/", label: "Dashboard", title: "Tagging progress, and what's waiting on the other pages" },
    // (The Library opens on its Dashboard tab; the server sends it on to Galleries when that's hidden.)
    { path: "/library", href: "/library/dashboard", label: "Library", title: "Browse and read your galleries" },
    // Tag images
    { path: "/tagging", label: "Tagging", title: "Tag images one at a time" },
    { path: "/batch", label: "Batch jobs", title: "Tag many images automatically" },
    // Fix what held tagging up
    { path: "/missing", label: "Missing tags", title: "Tags and performers the model wanted that aren't in Stash" },
    { path: "/accuracy", label: "Accuracy", title: "What you keep or drop, and per-tag thresholds" },
    // Organise Stash itself
    { path: "/details", label: "Tag details", title: "Add descriptions and images to tags and performers" },
    { path: "/hierarchy", label: "Tag hierarchy", title: "Parent tags suggested from Danbooru" },
    { path: "/duplicates", label: "Duplicates", title: "Find and merge tags and performers that are the same" },
  ];
  const GROUP_STARTS = new Set(["/tagging", "/missing", "/details"]); // a little gap before each group
  const here = location.pathname.replace(/\/+$/, "") || "/";

  const el = (tag, attrs = {}, ...children) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v);
    e.append(...children);
    return e;
  };

  const brand = el("a", { class: "nav-brand", href: "/", title: "Dashboard" },
    el("img", { class: "brand-icon", src: "/static/favicon.svg", alt: "", width: 20, height: 20 }),
    "Stash BooruTagger", el("span", { class: "app-version", id: "nav-version" }));
  // A page's own sub-pages count as it too (/library/gallery/12 is in the Library).
  const isHere = (p) => p.path === here || (p.path !== "/" && here.startsWith(p.path + "/"));
  const links = PAGES.map((p) => el("a", {
    id: "nav-" + (p.path.slice(1) || "dashboard"),
    class: ["nav-link", isHere(p) && "active", GROUP_STARTS.has(p.path) && "group-start"].filter(Boolean).join(" "),
    href: p.href || p.path, title: p.title, "aria-current": isHere(p) ? "page" : null,
  }, p.label));
  const settings = el("a", { id: "nav-settings", class: ["nav-settings button", here === "/settings" && "active"].filter(Boolean).join(" "),
    href: "/settings", title: "Settings", "aria-current": here === "/settings" ? "page" : null }, "⚙ Settings");
  const help = el("button", { id: "nav-help", class: "nav-help", type: "button", title: "Help for this page (?)",
    "aria-label": "Help", "aria-haspopup": "dialog" }, "?");
  const nav = el("nav", { class: "app-nav", "aria-label": "Pages" }, brand, el("div", { class: "nav-links" }, ...links),
    el("div", { class: "spacer" }), help, settings);
  document.currentScript.replaceWith(nav);

  // Help: static/help.html, one section per topic, shown in a dialog opened on this page's topic.
  // ? opens it from anywhere but a text box; Esc or a click outside closes it.
  let dialog = null;
  // This page's topic; else one in the same part of the app (the Library's Dashboard: Galleries); else the first.
  const topicFor = (sections) => {
    const paths = (s) => (s.dataset.paths || "").split(",").map((p) => p.trim()).filter(Boolean);
    const fits = (p) => (p.endsWith("/") && p !== "/" ? here.startsWith(p) : here === p);
    const part = (p) => p.split("/")[1] || "";
    return sections.find((s) => paths(s).some(fits))
      || (part(here) && sections.find((s) => paths(s).some((p) => part(p) === part(here)))) || sections[0];
  };
  async function openHelp() {
    if (!dialog) {
      const r = await fetch("/static/help.html");
      if (!r.ok) return;
      const doc = new DOMParser().parseFromString(await r.text(), "text/html");
      const sections = [...doc.querySelectorAll("section[id]")].map((s) => document.importNode(s, true));
      const body = el("article", { class: "help-body", tabindex: "-1" });
      const list = el("nav", { class: "help-topics", "aria-label": "Help topics" });
      const show = (s) => {
        body.replaceChildren(s);
        body.scrollTop = 0;
        for (const b of list.querySelectorAll("button")) b.classList.toggle("on", b.dataset.id === s.id);
      };
      let group = null;
      for (const s of sections) {
        if (s.dataset.group !== group) { group = s.dataset.group; list.append(el("div", { class: "help-group" }, group)); }
        const b = el("button", { type: "button", "data-id": s.id }, s.dataset.title || s.id);
        b.addEventListener("click", () => show(s));
        list.append(b);
      }
      const close = el("button", { type: "button", class: "help-close", title: "Close (Esc)", "aria-label": "Close" }, "×");
      close.addEventListener("click", () => dialog.close());
      dialog = el("dialog", { class: "help-dialog", "aria-label": "Help" },
        el("header", { class: "help-head" }, el("h1", {}, "Help"), close),
        el("div", { class: "help-main" }, list, body));
      dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); }); // (the backdrop)
      document.body.append(dialog);
      dialog.showTopic = () => show(topicFor(sections));
    }
    dialog.showTopic();
    dialog.showModal();
    dialog.querySelector(".help-body").focus();
  }
  help.addEventListener("click", openHelp);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "?" || e.ctrlKey || e.metaKey || e.altKey || dialog?.open) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable]")) return;
    e.preventDefault();
    openHelp();
  });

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
        ? `${info.running_jobs} batch job${info.running_jobs === 1 ? "" : "s"} running` : PAGES.find((p) => p.path === "/batch").title;
    } catch { /* the page shows its own connection errors */ }
  }
  refresh();
  setInterval(refresh, 15000);
})();
