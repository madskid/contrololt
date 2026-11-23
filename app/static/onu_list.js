// Configured & Diagnostics pages: full filters, server-side pagination, CSV export, and live updates.
const DIAG = window.LIST_MODE === "diag";
const S = {page: 1, perPage: 50, status: new Set(), signal: new Set(), ponType: ""};
const STATUS_BTNS = [["online", "Online", "#16a34a"], ["power_fail", "Power fail", "#d97706"], ["los", "LOS", "#dc2626"],
                     ["offline", "Offline", "#8b93a5"], ["unknown", "Unknown", "#7c8aa5"]];
const SIG_BTNS = [["good", "▂▄▆ Good", "#16a34a"], ["warn", "▂▄ Warning", "#d97706"], ["crit", "▂ Critical", "#dc2626"]];
const sel = (id, label) => `<label>${label}<select id="${id}"></select></label>`;
let pages = 1;
let liveRefreshTimer = null;
let liveRefreshInProgress = false;
const listedRx = (status, value) => DIAG ? (status === "power_fail" ? null : value) : opticalValue(status, value);

$("#filters").innerHTML = `<div class="filters">
  <label class="wide">Search<input id="f-q" placeholder="SN, MAC, name, address, contact, PPPoE, external ID"></label>
  ${sel("f-olt", "OLT")}${sel("f-slot", "Board")}${sel("f-pon", "Port")}${sel("f-zone", "Zone")}${sel("f-odb", DIAG ? "Splitter" : "ODB")}
  ${DIAG ? "" : sel("f-vlan", "VLAN")}${sel("f-type", "ONU type")}${DIAG ? "" : sel("f-profile", "Profile")}
  ${DIAG ? '<label>Changed from<input id="f-from" type="date"></label><label>Changed to<input id="f-to" type="date"></label>' : ""}
</div>
<div class="filters-bar">
  <label>PON type<span class="seg" id="seg-pon-type"><button type="button" data-pon="" class="on">All</button><button type="button" data-pon="epon">EPON</button><button type="button" data-pon="gpon">GPON</button></span></label>
  <label>Status<span class="seg" id="seg-status">${STATUS_BTNS.map(([k, l, c]) => `<button type="button" data-k="${k}" title="${l}"><span class="dotc" style="background:${c}"></span>${l}</button>`).join("")}</span></label>
  <label>Signal<span class="seg" id="seg-signal">${SIG_BTNS.map(([k, l, c]) => `<button type="button" data-k="${k}" style="color:${c}">${l}</button>`).join("")}</span></label>
  <span class="row gap push"><span class="rows-picker"><label for="f-per-page">Rows</label><select id="f-per-page"><option value="50">50</option><option value="100">100</option><option value="150">150</option></select></span><button type="button" id="f-reset">Reset</button><button type="button" id="f-refresh">Refresh</button><a class="btn" id="f-export" href="#">Export CSV</a></span>
</div>`;

const COLS = DIAG ? [
  ["Status", o => badge(o.status), "st"], ["Rx OLT", o => rxbar(listedRx(o.status, o.olt_rx_power), o.rx_warn, o.rx_crit), "rxl"],
  ["Rx ONU", o => rxbar(listedRx(o.status, o.rx_power), o.rx_warn, o.rx_crit), "rxo"], ["Distance", o => o.distance_m == null ? "—" : o.distance_m + " m"],
  ["Name", o => esc(o.name) || "—"], ["SN / MAC", o => `<a href="/onus/${o.id}">${esc(o.sn)}</a>`],
  ["Zone", o => esc(o.zone) || "—"], ["Splitter", o => esc(o.odb) || "—"],
  ["ONU", o => `${esc(o.olt_name)}<div class="muted small">${esc(o.location)}</div>`], ["Changed", o => fmtChanged(o.status_changed_at)],
] : [
  ["Status", o => badge(o.status), "st"], ["View", o => `<a class="btn" href="/onus/${o.id}">View</a>`],
  ["Name", o => esc(o.name) || "—"], ["SN / MAC", o => esc(o.sn)],
  ["ONU", o => `${esc(o.olt_name)}<div class="muted small">${esc(o.location)}</div>`],
  ["Zone", o => esc(o.zone) || "—"], ["ODB", o => esc(o.odb) || "—"],
  ["Signal", o => rxbar(opticalValue(o.status, o.rx_power), o.rx_warn, o.rx_crit), "rxo"],
  ["B/R", o => o.mode === "bridge" ? "Bridge" : (o.mode === "routing" || o.conn_type) ? "R" + (o.conn_type ? ": " + esc(o.conn_type.toUpperCase()) : "") : "—"],
  ["VLAN", o => o.vlan ?? "—"], ["Type", o => esc(o.onu_type)], ["Auth date", o => fmtDate(o.auth_date)],
];
$("#onu-table thead").innerHTML = "<tr>" + COLS.map(c => `<th>${c[0]}</th>`).join("") + "</tr>";

function params(extra = {}) {
  const p = new URLSearchParams();
  [["olt_id", "f-olt"], ["slot", "f-slot"], ["pon", "f-pon"], ["zone_id", "f-zone"], ["odb_id", "f-odb"], ["vlan", "f-vlan"],
   ["onu_type", "f-type"], ["profile_id", "f-profile"], ["q", "f-q"], ["changed_from", "f-from"], ["changed_to", "f-to"]]
    .forEach(([k, id]) => { const el = $("#" + id); if (el && el.value) p.set(k, el.value); });
  if (S.status.size) p.set("status", [...S.status].join(","));
  if (S.signal.size) p.set("signal", [...S.signal].join(","));
  if (S.ponType) p.set("pon_type", S.ponType);
  if (DIAG) p.set("sort", "changed");
  Object.entries(extra).forEach(([k, v]) => p.set(k, v));
  return p;
}
function row(o) {
  return `<tr data-id="${o.id}" data-warn="${o.rx_warn}" data-crit="${o.rx_crit}">` +
    COLS.map(c => `<td${c[2] ? ` class="${c[2]}"` : ""}>${c[1](o)}</td>`).join("") + "</tr>";
}
async function load() {
  const r = await api("/api/onus?" + params({page: S.page, per_page: S.perPage}));
  $("#onu-table tbody").innerHTML = r.items.map(row).join("") || `<tr><td colspan="${COLS.length}" class="muted">No matching ONUs found.</td></tr>`;
  tiles($("#tiles"), r.counts);
  pages = Math.max(1, Math.ceil(r.total / r.per_page));
  const a = r.total ? (r.page - 1) * r.per_page + 1 : 0, b = Math.min(r.total, r.page * r.per_page);
  $("#count").textContent = `${a}-${b} ONUs of ${r.total} displayed`;
  $$(".pageinfo").forEach(e => e.textContent = `${S.page} / ${pages}`);
  $$(".prev").forEach(e => e.disabled = S.page <= 1); $$(".next").forEach(e => e.disabled = S.page >= pages);
  $("#f-export").href = "/api/onus-export?" + params();
  if (DIAG && $("#f-olt").value) {
    setTimeout(() => liveRefresh().catch(e => toast(e.message, true)), 0);
  }
}
const reload = () => { S.page = 1; load().catch(e => toast(e.message, true)); };

function applyFilters() {
  S.page = 1;
  load()
    .then(() => {
      startLiveRefresh();
      return liveRefresh().catch(e => toast(e.message, true));
    })
    .catch(e => toast(e.message, true));
}

async function liveRefresh() {
  if (liveRefreshInProgress) return;
  const oltId = $("#f-olt").value;
  if (!oltId) return load().catch(e => toast(e.message, true));
  const slot = $("#f-slot").value;
  const pon = $("#f-pon").value;
  const p = new URLSearchParams({olt_id: oltId});
  if (slot) p.set("slot", slot);
  if (pon) p.set("pon", pon);
  const rows = $$("#onu-table tbody tr[data-id]");
  if (!rows.length) return;
  rows.forEach(tr => p.append("cli_ids", tr.dataset.id));
  if (DIAG) p.set("diagnostics", "true");
  liveRefreshInProgress = true;
  try {
    const result = await api("/api/onus/live-refresh?" + p, {method: "POST"});
    for (const c of result.changes || []) {
      const tr = document.querySelector(`#onu-table tr[data-id="${c.id}"]`);
      if (!tr) continue;
      const w = +tr.dataset.warn, k = +tr.dataset.crit;
      tr.querySelector(".st").innerHTML = badge(c.status);
      const o = tr.querySelector(".rxo");
      if (o) o.innerHTML = rxbar(listedRx(c.status, c.rx_power), w, k);
      const l = tr.querySelector(".rxl");
      if (l) l.innerHTML = rxbar(listedRx(c.status, c.olt_rx_power), w, k);
    }
  } finally {
    liveRefreshInProgress = false;
  }
}

function startLiveRefresh() {
  if (liveRefreshTimer) clearInterval(liveRefreshTimer);
  liveRefreshTimer = setInterval(() => {
    if (document.hidden) return;
    liveRefresh().catch(e => toast(e.message, true));
  }, $("#f-slot").value && $("#f-pon").value ? 30000 : 60000);
}
document.addEventListener("visibilitychange", () => {
  if (DIAG && !document.hidden) liveRefresh().catch(e => toast(e.message, true));
});

async function loadFilters(oltId) {
  const f = await api("/api/filters" + (oltId ? `?olt_id=${oltId}` : ""));
  window.FILTERS = f;
  if (!oltId) fillSelect($("#f-olt"), f.olts, "id", "name");
  fillSelect($("#f-slot"), f.boards.map(b => ({v: b, l: b})), "v", "l");
  fillPorts();
  fillSelect($("#f-zone"), f.zones, "id", "name"); fillSelect($("#f-odb"), f.odbs, "id", "name");
  if ($("#f-vlan")) fillSelect($("#f-vlan"), f.vlans.map(v => ({v, l: v})), "v", "l");
  fillSelect($("#f-type"), f.onu_types.map(t => ({v: t, l: t})), "v", "l");
  if ($("#f-profile")) fillSelect($("#f-profile"), f.profiles.map(p => ({id: p.id, name: `${p.name} (${p.direction === "download" ? "DL" : "UL"})`})), "id", "name");
}
function fillPorts() {
  const slot = $("#f-slot").value, ports = (window.FILTERS?.ports || []).filter(p => !slot || String(p.slot) === slot);
  fillSelect($("#f-pon"), [...new Set(ports.map(p => p.pon))].map(v => ({v, l: v})), "v", "l");
}
$("#f-olt").onchange = async () => { $("#f-slot").value = ""; $("#f-pon").value = ""; await loadFilters($("#f-olt").value); applyFilters(); };
$("#f-slot").onchange = () => { fillPorts(); applyFilters(); };
$("#f-pon").onchange = () => applyFilters();
["f-zone", "f-odb", "f-vlan", "f-type", "f-profile", "f-from", "f-to"].forEach(id => { const e = $("#" + id); if (e) e.onchange = reload; });
$("#f-q").oninput = debounce(reload);
$("#f-per-page").onchange = () => {
  S.perPage = Number($("#f-per-page").value) || 50;
  reload();
};
function toggle(segId, set) {
  $(segId).onclick = e => {
    const b = e.target.closest("button[data-k]"); if (!b) return;
    set.has(b.dataset.k) ? set.delete(b.dataset.k) : set.add(b.dataset.k);
    b.classList.toggle("on", set.has(b.dataset.k)); reload();
  };
}
toggle("#seg-status", S.status); toggle("#seg-signal", S.signal);
$("#seg-pon-type").onclick = e => {
  const b = e.target.closest("button[data-pon]");
  if (!b) return;
  S.ponType = b.dataset.pon;
  $$("#seg-pon-type button").forEach(option => option.classList.toggle("on", option === b));
  reload();
};
$("#f-reset").onclick = () => { $$("#filters input, #filters select").forEach(e => e.value = ""); S.status.clear(); S.signal.clear();
  S.ponType = ""; $$("#filters .seg button").forEach(b => b.classList.remove("on"));
  S.perPage = 50; $("#f-per-page").value = "50";
  $("#seg-pon-type button[data-pon='']").classList.add("on"); loadFilters().then(applyFilters); };
$("#f-refresh").onclick = () => liveRefresh().catch(e => toast(e.message, true));
$$(".prev").forEach(b => b.onclick = () => {
  if (S.page > 1) { S.page--; load().then(liveRefresh).catch(e => toast(e.message, true)); }
});
$$(".next").forEach(b => b.onclick = () => {
  if (S.page < pages) { S.page++; load().then(liveRefresh).catch(e => toast(e.message, true)); }
});

onEvent(m => {
  if (m.type === "onus") for (const c of m.changes) {
    const tr = document.querySelector(`#onu-table tr[data-id="${c.id}"]`); if (!tr) continue;
    const w = +tr.dataset.warn, k = +tr.dataset.crit;
    tr.querySelector(".st").innerHTML = badge(c.status);
    const o = tr.querySelector(".rxo"); if (o) o.innerHTML = rxbar(listedRx(c.status, c.rx_power), w, k);
    const l = tr.querySelector(".rxl"); if (l) l.innerHTML = rxbar(listedRx(c.status, c.olt_rx_power), w, k);
  } else if (m.type === "onus_reload") load().catch(() => {});
});
const initialProfileId = new URLSearchParams(location.search).get("profile_id");
loadFilters().then(() => {
  if (!DIAG && initialProfileId && [...$("#f-profile").options].some(option => option.value === initialProfileId)) {
    $("#f-profile").value = initialProfileId;
  }
  return load();
}).then(() => {
  startLiveRefresh();
  if ($("#f-olt").value) return liveRefresh().catch(e => toast(e.message, true));
}).catch(e => toast(e.message, true));
