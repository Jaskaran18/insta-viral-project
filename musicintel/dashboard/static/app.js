async function api(method, url, body) {
  const res = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}
function toast(msg) {
  const t = document.getElementById("toast"); t.textContent = msg; t.style.display = "block";
  clearTimeout(window.__t); window.__t = setTimeout(() => (t.style.display = "none"), 4000);
}
async function runJob(type, payload) {
  try { const r = await api("POST", "/api/jobs", { type, payload: payload || {} }); toast(`Queued ${type} (job #${r.job_id})`); }
  catch (e) { toast("Error: " + e.message); }
}
async function act(method, url, body, reload = true) {
  try { const r = await api(method, url, body); toast("Done"); if (reload) setTimeout(() => location.reload(), 600); return r; }
  catch (e) { toast("Error: " + e.message); }
}
function lines(id) { return document.getElementById(id).value.split(/\s+/).map(s => s.trim()).filter(Boolean); }
function pollDownloads() {
  if (!document.querySelector("[data-downloading]")) return;
  setTimeout(async () => {
    const rows = await api("GET", "/api/downloads");
    let active = false;
    rows.forEach(r => {
      const bar = document.querySelector(`[data-progress="${r.id}"]`);
      if (bar) bar.style.width = Math.round((r.progress || 0) * 100) + "%";
      const st = document.querySelector(`[data-status="${r.id}"]`);
      if (st) st.textContent = r.status;
      if (r.status === "pending" || r.status === "downloading") active = true;
    });
    if (active) pollDownloads(); else location.reload();
  }, 1500);
}
document.addEventListener("DOMContentLoaded", pollDownloads);
