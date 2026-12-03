const root = document.documentElement;

// Theme switcher
function markActive() {
  const t = root.getAttribute("data-theme");
  document.querySelectorAll("[data-set-theme]").forEach(b =>
    b.classList.toggle("active", b.dataset.setTheme === t));
}
document.querySelectorAll("[data-set-theme]").forEach(btn => {
  btn.addEventListener("click", () => {
    root.setAttribute("data-theme", btn.dataset.setTheme);
    try { localStorage.setItem("theme", btn.dataset.setTheme); } catch (e) {}
    markActive();
  });
});
markActive();

// Font resizer
let size = parseFloat(getComputedStyle(root).getPropertyValue("--fs")) || 1.25;
function setSize(n) {
  size = +Math.min(1.8, Math.max(1, n)).toFixed(2);
  root.style.setProperty("--fs", size + "rem");
  try { localStorage.setItem("fontsize", size); } catch (e) {}
}
const smaller = document.getElementById("smaller");
const larger = document.getElementById("larger");
if (smaller) smaller.addEventListener("click", () => setSize(size - 0.1));
if (larger) larger.addEventListener("click", () => setSize(size + 0.1));

// Reading progress
const bar = document.getElementById("progress");
window.addEventListener("scroll", () => {
  const total = Math.max(1, root.scrollHeight - root.clientHeight);
  bar.style.width = (root.scrollTop / total * 100) + "%";
}, { passive: true });

// Soft page fades
function go(url) {
  if (!url) return;
  document.body.classList.add("leaving");
  setTimeout(() => { window.location.href = url; }, 280);
}
document.querySelectorAll("a[href^='/']").forEach(a => {
  a.addEventListener("click", e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    go(a.href);
  });
});
window.addEventListener("pageshow", () => document.body.classList.remove("leaving"));

// Swipe and arrow keys move between chapters
const reader = document.querySelector(".reading[data-chapter]");
if (reader) {
  const prev = reader.dataset.prev, next = reader.dataset.next;
  let x0 = 0, y0 = 0, t0 = 0, ignore = false;

  reader.addEventListener("touchstart", e => {
    ignore = !!e.target.closest(".toolbar, a, button");
    const t = e.changedTouches[0];
    x0 = t.clientX; y0 = t.clientY; t0 = Date.now();
  }, { passive: true });

  reader.addEventListener("touchend", e => {
    if (ignore || String(window.getSelection())) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - x0, dy = t.clientY - y0;
    if (Math.abs(dx) < 70 || Math.abs(dx) < Math.abs(dy) * 1.8 || Date.now() - t0 > 700) return;
    go(dx < 0 ? next : prev);
  }, { passive: true });

  document.addEventListener("keydown", e => {
    if (e.key === "ArrowRight") go(next);
    if (e.key === "ArrowLeft") go(prev);
  });
}