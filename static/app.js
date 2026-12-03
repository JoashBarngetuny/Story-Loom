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
document.querySelectorAll("a[href^='/']").forEach(a => {
  a.addEventListener("click", e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    document.body.classList.add("leaving");
    setTimeout(() => { window.location.href = a.href; }, 280);
  });
});
window.addEventListener("pageshow", () => document.body.classList.remove("leaving"));