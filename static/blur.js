"use strict";
// "Blur all images" setting (an NSFW filter, e.g. for screenshots). Loaded in each page's <head>:
// the choice is remembered in localStorage so images are blurred from the first paint, then
// checked against the saved setting. The tagging page calls applyBlur() after Settings are saved.
const BLUR_KEY = "boorutagger.blur";

function applyBlur(on) {
  document.documentElement.classList.toggle("blur-images", !!on);
  try { localStorage.setItem(BLUR_KEY, on ? "1" : "0"); } catch { /* storage unavailable */ }
}

try { if (localStorage.getItem(BLUR_KEY) === "1") document.documentElement.classList.add("blur-images"); } catch { /* ignore */ }
fetch("/api/settings").then((r) => (r.ok ? r.json() : null)).then((s) => s && applyBlur(s.blur_images)).catch(() => {});
