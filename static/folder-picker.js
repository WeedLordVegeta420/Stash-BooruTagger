"use strict";
// Folder picker for the search boxes: browse Stash's library folders (like Stash's own
// Selective Scan dialog) and pick one. Shared by the tagging and Batch pages.
//
//   const path = await pickFolder(startPath);   // null when cancelled
//   box.value = folderSearchText(path);         // "Z:\Pics\Artist\" — matches that folder and below

// Search text that matches images in a folder and its subfolders: the path in quotes, with a
// trailing separator so "Pics\Art" doesn't also match "Pics\Artwork".
function folderSearchText(path) {
  const sep = path.includes("\\") ? "\\" : "/";
  return `"${path.replace(/[\\/]+$/, "")}${sep}"`;
}

// The folder in a search box filled by the picker (to open the picker there again), or "".
function folderFromSearchText(text) {
  const m = /^"(.+?)[\\/]?"$/.exec((text || "").trim());
  return m ? m[1] : "";
}

function pickFolder(start = "") {
  return new Promise((resolve) => {
    const h = (tag, attrs = {}, ...kids) => {
      const e = document.createElement(tag);
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "class") e.className = v;
        else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
        else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
      }
      for (const c of kids.flat()) if (c != null && c !== false) e.append(c);
      return e;
    };
    const base = (p) => p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;

    let current = null; // {path (null = the library list), parent, directories}
    let token = 0;
    const where = h("div", { class: "fp-path" });
    const filter = h("input", { type: "search", placeholder: "Filter folders…", class: "fp-filter" });
    const list = h("ul", { class: "fp-list" });
    const msg = h("div", { class: "err-text small", hidden: true });
    const up = h("button", { type: "button", title: "Parent folder" }, "↑ Up");
    const ok = h("button", { type: "button", class: "primary" }, "OK");
    const cancel = h("button", { type: "button" }, "Cancel");
    const dialog = h("dialog", { class: "folder-picker" },
      h("div", { class: "fp-body" },
        h("h2", {}, "Pick a folder"),
        h("p", { class: "muted small" }, "Open a folder, then click OK to search in it (subfolders included)."),
        h("div", { class: "row fp-nav" }, up, where),
        filter, list, msg,
        h("div", { class: "row fp-actions" }, h("div", { class: "spacer" }), cancel, ok)));

    function render() {
      where.textContent = current.path || "Stash libraries";
      where.title = current.path || "";
      up.disabled = !current.path;
      ok.disabled = !current.path;
      const f = filter.value.trim().toLowerCase();
      const dirs = current.directories.filter((d) => !f || base(d).toLowerCase().includes(f));
      list.replaceChildren(...dirs.map((d) => h("li", {},
        h("button", { type: "button", class: "fp-dir", title: d, onclick: () => go(d) },
          h("span", { class: "fp-icon", "aria-hidden": "true" }, "📁"), current.path ? base(d) : d))));
      if (!dirs.length) list.append(h("li", { class: "muted small fp-none" },
        f ? "No folders match the filter." : current.path ? "No subfolders." : "Stash has no library folders for images."));
    }

    async function go(path, fallback = true) {
      const mine = ++token;
      msg.hidden = true;
      list.replaceChildren(h("li", { class: "muted small fp-none" }, h("span", { class: "spinner" }), " Loading…"));
      try {
        const r = await fetch("/api/folders?" + new URLSearchParams(path ? { path } : {}));
        const body = await r.json();
        if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
        if (mine !== token) return;
        current = body;
        filter.value = "";
        render();
        filter.focus();
      } catch (e) {
        if (mine !== token) return;
        if (fallback && path) return go("", false); // e.g. a folder that's gone: start from the libraries
        msg.textContent = e.message;
        msg.hidden = false;
        if (current) render();
        else list.replaceChildren();
      }
    }

    function close(result) {
      dialog.close();
      dialog.remove();
      resolve(result);
    }

    up.onclick = () => current && go(current.parent || "");
    ok.onclick = () => current?.path && close(current.path);
    cancel.onclick = () => close(null);
    filter.oninput = () => current && render();
    dialog.addEventListener("cancel", (e) => { e.preventDefault(); close(null); }); // Esc
    dialog.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target === filter) {
        e.preventDefault();
        const only = list.querySelectorAll(".fp-dir");
        if (only.length === 1) only[0].click(); // filtered down to one: open it
        else if (!ok.disabled) ok.click();
      } else if (e.key === "Backspace" && e.target === filter && !filter.value && !up.disabled) {
        e.preventDefault();
        up.click();
      }
    });
    document.body.append(dialog);
    dialog.showModal();
    go(start);
  });
}

// Puts a folder button next to a search box: picking a folder fills the box and fires "input"
// (so the page reacts as if it had been typed).
function addFolderButton(input) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "folder-btn";
  btn.title = "Pick a Stash library folder to search in";
  btn.setAttribute("aria-label", btn.title);
  btn.textContent = "📁";
  btn.onclick = async () => {
    const path = await pickFolder(folderFromSearchText(input.value));
    if (path == null) return;
    input.value = folderSearchText(path);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const wrap = document.createElement("div");
  wrap.className = "search-with-folder";
  input.replaceWith(wrap);
  wrap.append(input, btn);
  // Disabled with its search box (e.g. the tagging page's review queue).
  new MutationObserver(() => (btn.disabled = input.disabled)).observe(input, { attributes: true, attributeFilter: ["disabled"] });
  btn.disabled = input.disabled;
  return btn;
}
