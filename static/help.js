"use strict";
// The in-app help (static/help.html, one section per topic), in a dialog opened on this page's topic:
// by any button with data-help (the ? in the nav bar, or in the reader's top bar), or by the ? key
// from anywhere but a text box. Esc or a click outside closes it. window.helpOpen() says whether it's
// open (the reader leaves its own keys alone then).
(() => {
  const here = location.pathname.replace(/\/+$/, "") || "/";
  const el = (tag, attrs = {}, ...children) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v);
    e.append(...children);
    return e;
  };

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
      body.addEventListener("click", (e) => { // a link to another topic (href="#its-id") opens it here
        const a = e.target.closest('a[href^="#"]');
        const s = a && sections.find((x) => x.id === a.getAttribute("href").slice(1));
        if (s) { e.preventDefault(); show(s); }
      });
      document.body.append(dialog);
      dialog.showTopic = () => show(topicFor(sections));
    }
    dialog.showTopic();
    dialog.showModal();
    dialog.querySelector(".help-body").focus();
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "?" || e.ctrlKey || e.metaKey || e.altKey || dialog?.open) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable]")) return;
    e.preventDefault();
    openHelp();
  });

  document.addEventListener("click", (e) => { if (e.target.closest?.("[data-help]")) openHelp(); });
  window.helpOpen = () => !!dialog?.open;
})();
