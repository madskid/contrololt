let F = null, ITEMS = [], SCANNED_OLTS = 0;
const PENDING_MOVE_KEYS = new Set();
let matchError = "";
const pendingMoveKey = item =>
  `${item.olt_id}:${item.slot}:${item.pon}:${String(item.sn || "").trim().toUpperCase()}`;
async function init() {
  F = await api("/api/filters");
  fillSelect($("#olt"), F.olts, "id", "name", "All OLTs");
}

async function checkRegistered() {
  const sns = [...new Set(ITEMS.map(o => String(o.sn || "").trim()).filter(Boolean))];
  if (!sns.length) {
    matchError = "";
    return;
  }
  const result = await api("/api/unconfigured/registered", {method: "POST", body: {sns}});
  const registered = result.registered || {};
  ITEMS.forEach(o => { o.registered_sources = registered[String(o.sn || "").trim().toUpperCase()] || []; });
  matchError = "";
}

function renderItems(scanned) {
  $("#tbl tbody").innerHTML = ITEMS.map((o, i) => {
    const sources = Array.isArray(o.registered_sources) ? o.registered_sources : [];
    const action = matchError ? "check" : sources.length ? "move" : "register";
    const label = sources.length && !matchError ? "Move" : "Authorize";
    return `<tr><td data-label="OLT">${esc(o.olt_name)}</td><td data-label="Board">${o.slot}</td><td data-label="Port">${o.pon}</td><td data-label="ONU index">${esc(o.location)}</td>
      <td data-label="SN"><b>${esc(o.sn)}</b></td><td data-label="State">${esc(o.state || o.model || "")}</td><td data-label="Action"><button class="sm primary" data-i="${i}" data-act="${action}">${label}</button></td></tr>`;
  }).join("") || `<tr><td colspan="7" class="muted">No ONUs awaiting registration (${scanned} OLTs scanned).</td></tr>`;
}

async function scan() {
  const b = $("#scan"), id = $("#olt").value; b.disabled = true; b.textContent = "Scanning…";
  $("#errors").innerHTML = ""; $("#tbl tbody").innerHTML = "";
  try {
    const r = await api("/api/unconfigured" + (id ? `?olt_id=${id}` : ""));
    SCANNED_OLTS = r.scanned;
    ITEMS = r.items.filter(item => !PENDING_MOVE_KEYS.has(pendingMoveKey(item)));
    matchError = "";
    try {
      await checkRegistered();
    } catch (error) {
      matchError = error.message;
    }
    renderItems(SCANNED_OLTS);
    $("#errors").innerHTML = [...r.errors.map(e => `<div class="card pad err">${esc(e.olt)}: ${esc(e.error)}</div>`),
      ...(matchError ? [`<div class="card pad err" id="sn-match-error">Could not check whether scanned serial numbers are already registered: ${esc(matchError)}. Retry the SN check before choosing an action.</div>`] : [])].join("");
    $("#raw").textContent = Object.entries(r.raw).map(([k, v]) => `### ${k}\n${v}`).join("\n\n") || "(empty)";
  } catch (e) { toast(e.message, true); } finally { b.disabled = false; b.textContent = "Scan"; }
}
$("#scan").onclick = scan;

async function monitorMoveJob(job, item) {
  const started = Date.now();
  const pendingKey = pendingMoveKey(item);
  try {
    let result;
    do {
      await new Promise(resolve => setTimeout(resolve, 1500));
      const jobs = await api("/api/onu-moves");
      result = jobs.rows.find(row => row.id === job.id);
      if (!result) throw new Error(`Move job ${job.id} is not in the latest job list. Check /api/onu-moves.`);
      if (Date.now() - started > 180000) {
        throw new Error(`Move job ${job.id} is still ${result.status}. Check the worker and verify the ONU on the OLT before retrying.`);
      }
    } while (result.status === "scheduled" || result.status === "running");

    if (result.status !== "completed") {
      PENDING_MOVE_KEYS.delete(pendingKey);
      toast(result.result || `Move job ${job.id} failed.`, true);
      await scan();
      return;
    }
    PENDING_MOVE_KEYS.delete(pendingKey);
    toast(`${job.sn} moved: ${job.source} → ${job.target}`);
    await scan();
  } catch (error) {
    toast(error.message, true);
  }
}

function openMove(it) {
  const sources = it.registered_sources;
  const form = $("#move-form");
  const sourceOptions = sources.map((source, index) =>
    `<option value="${index}">${esc(source.sn)} · ${esc(source.name || "ONU")} · ${esc(source.olt)} ${source.slot}/${source.pon}:${source.onu_number} · ${source.olt_id === it.olt_id ? "same OLT" : "different OLT"}</option>`
  ).join("");
  form.innerHTML = `<h3>Move registered ONU ${esc(it.sn)}</h3>
    <div class="reg-summary muted">Destination detected on <b>${esc(it.olt_name)}</b>, board ${it.slot}, PON ${it.pon}.</div>
    <label>Current registered ONU<select name="source_onu_id" required>${sourceOptions}</select></label>
    <div class="reg-notice" id="move-notice"></div>
    <div class="row end"><button type="button" id="move-cancel">Cancel</button><button type="submit" class="primary">Move ONU within this OLT</button></div>`;
  const dlg = $("#move-dialog");
  $("#move-cancel").onclick = () => dlg.close();
  const submit = form.querySelector('button[type="submit"]');
  const updateMoveAction = () => {
    const source = sources[Number(form.elements.source_onu_id.value)];
    const sameOlt = source?.olt_id === it.olt_id;
    submit.textContent = sameOlt ? "Move ONU within this OLT" : "Delete on old OLT first";
    submit.disabled = !source?.write_enabled || (sameOlt && !it.write_enabled);
    $("#move-notice").textContent = sameOlt
      ? "The bridge configuration will move to the detected PON on this same OLT. Source ONU removal and destination registration are handled automatically. Routing PPPoE and unsupported custom settings cannot be moved."
      : "Cross-OLT moves are not supported. Delete the registration on the old OLT first; then scan and authorize the detected ONU on the new OLT. This does not provision the destination automatically.";
  };
  form.elements.source_onu_id.onchange = updateMoveAction;
  updateMoveAction();
  form.onsubmit = async event => {
    event.preventDefault();
    const source = sources[Number(form.elements.source_onu_id.value)];
    if (!source) return;
    const sameOlt = source.olt_id === it.olt_id;
    if (!sameOlt && !confirm(
      `Delete ${it.sn} from the old OLT ${source.olt} ${source.slot}/${source.pon}:${source.onu_number}? You must authorize it separately on ${it.olt_name} afterward.`
    )) return;
    submit.disabled = true;
    let deleteQueued = false;
    let moveJobId = null;
    let progressTimer = null;
    try {
      if (sameOlt) {
        const preflightStarted = Date.now();
        $("#move-cancel").disabled = true;
        submit.textContent = "Reading source… 0s";
        $("#move-notice").textContent = "Reading and validating the source ONU configuration. No OLT changes have been made yet.";
        progressTimer = setInterval(() => {
          const elapsed = Math.floor((Date.now() - preflightStarted) / 1000);
          submit.textContent = `Reading source… ${elapsed}s`;
          $("#move-notice").textContent =
            `Reading and validating the source ONU configuration (${elapsed}s). No OLT changes have been made yet.`;
        }, 1000);
        let job;
        try {
          job = await api("/api/onu-moves", {method: "POST", body: {
            source_onu_id: source.id, target_olt_id: it.olt_id, target_slot: it.slot, target_pon: it.pon,
          }});
        } finally {
          clearInterval(progressTimer);
          progressTimer = null;
        }
        moveJobId = job.id;
        deleteQueued = true;
        const key = pendingMoveKey(it);
        PENDING_MOVE_KEYS.add(key);
        ITEMS = ITEMS.filter(item => pendingMoveKey(item) !== key);
        renderItems(SCANNED_OLTS);
        dlg.close();
        toast(`Move job ${job.id} started in background: ${job.sn} ${job.source} → ${job.target}`);
        void monitorMoveJob(job, it);
        return;
      }

      submit.textContent = "Deleting on old OLT…";
      $("#move-cancel").disabled = true;
      const job = await api(`/api/onus/${source.id}/delete`, {method: "POST", body: {confirm: true}});
      deleteQueued = true;
      const started = Date.now();
      let result;
      do {
        await new Promise(resolve => setTimeout(resolve, 1500));
        result = await api(`/api/onu-deletions/${job.id}`);
        if (result.status === "failed") throw new Error(result.message || "ONU deletion failed.");
        if (Date.now() - started > 180000) throw new Error("Deletion is still running. Check ONU status before retrying.");
      } while (result.status !== "completed");
      dlg.close();
      toast(`Old registration deleted. Scan and authorize ${it.sn} on ${it.olt_name}.`);
      await scan();
    } catch (error) {
      clearInterval(progressTimer);
      const message = error.message === "Method Not Allowed" && moveJobId
        ? `Move job ${moveJobId} was submitted, but this server rejected the status check. Restart/update ControlOLT, then verify the job at /api/onu-moves before retrying.`
        : error.message;
      toast(message, true);
      if (deleteQueued) {
        $("#move-cancel").disabled = false;
        $("#move-cancel").textContent = "Close";
        submit.disabled = true;
        submit.textContent = "Job submitted — do not retry";
      } else {
        $("#move-cancel").disabled = false;
        updateMoveAction();
      }
    }
  };
  dlg.showModal();
}

async function openRegister(it) {
  const [vl, pon, ot] = await Promise.all([api(`/api/olts/${it.olt_id}/vlans`), api(`/api/olts/${it.olt_id}/pon-ports`),
    api(`/api/olts/${it.olt_id}/onu-types`)]);
  const port = pon.slots.flatMap(s => s.ports).find(p => p.slot === it.slot && p.port === it.pon);
  const used = port ? port.total : 0, cap = port ? port.capacity : 128;
  const sp = (d) => F.profiles.filter(p => p.direction === d);
  const opt = (arr, lab = x => x.name) => '<option value="">—</option>' + arr.map(x => `<option value="${x.id}">${esc(lab(x))}</option>`).join("");
  // VLAN choices come from this OLT's database (VLAN 1 is the default and is not offered). ONU types come from this OLT and Settings.
  const vlans = vl.rows.filter(v => v.vlan > 1);
  const vlanOpts = vlans.length ? '<option value="">— select VLAN —</option>' + vlans.map(v => `<option value="${v.vlan}">${v.vlan}${v.name ? " — " + esc(v.name) : ""}</option>`).join("")
    : '<option value="">(no VLANs on this OLT — add them in Settings → OLTs → VLANs)</option>';
  const tOpt = t => `<option value="${esc(t.name)}">${esc(t.name)}${t.eth_ports != null ? ` (${t.eth_ports} eth)` : ""}</option>`;
  const typeOpts = rows => {
    const onOlt = rows.filter(t => t.on_olt), other = rows.filter(t => !t.on_olt);
    return rows.length ? '<option value="">— select ONU type —</option>' +
      (onOlt.length ? `<optgroup label="Available on this OLT">${onOlt.map(tOpt).join("")}</optgroup>` : "") +
      (other.length ? `<optgroup label="Settings → ONU types (may not exist on OLT)">${other.map(tOpt).join("")}</optgroup>` : "")
      : '<option value="">(no ONU types — click ↻ OLT or add one in Settings → ONU types)</option>';
  };
  const form = $("#reg-form");
  form.innerHTML = `<h3>Authorize ONU ${esc(it.sn)}</h3>
    <div class="reg-summary muted small">OLT <b>${esc(it.olt_name)}</b> · board ${it.slot} · port ${it.pon} · used <span class="usage"><i style="width:${used / cap * 100}%"></i></span> ${used}/${cap} (${cap - used} available)</div>
    <section class="reg-section">
      <h4>Access configuration</h4>
      <div class="grid2">
        <label>ONU type<span class="row gap"><select name="onu_type" required style="flex:1;min-width:0">${typeOpts(ot.rows)}</select><button type="button" class="sm" id="rg-types" title="Reload ONU types from the OLT (show onu-type gpon)">↻ OLT</button></span></label>
        <label>ONU mode<select name="mode"><option value="onu_pppoe">Bridge (PPPoE configured at ONU)</option><option value="bridge">Bridge only (Ethernet)</option><option value="routing">Routing (PPPoE on ONU)</option></select></label>
        <div class="wide reg-notice" id="onu-pppoe-hint" hidden>PPPoE credentials will be configured in the ONU web interface. The OLT will bridge this VLAN and will not receive the credentials.</div>
        <label>User VLAN-ID<select name="vlan" required>${vlanOpts}</select></label>
        <label>Service name<input name="service" value="PPPOE" required></label>
        <label>Download speed<select name="dl_profile_id" required>${opt(sp("download"))}</select></label>
        <label>Upload speed<select name="ul_profile_id" required>${opt(sp("upload"))}</select></label>
        <label class="pp" hidden>PPPoE username<input name="pppoe_user" autocomplete="username"></label>
        <label class="pp" hidden>PPPoE password<input name="pppoe_password" type="password" autocomplete="new-password"></label>
      </div>
    </section>
    <section class="reg-section">
      <h4>Subscriber information</h4>
      <div class="grid2">
        <label>Name<input name="name" maxlength="64" required></label>
        <label>ONU external ID<input name="external_id" value="${esc(it.sn)}" maxlength="64"></label>
        <label>Zone<select name="zone_id">${opt(F.zones)}</select></label>
        <label>ODB (Splitter)<select name="odb_id">${opt(F.odbs)}</select></label>
        <label>Contact<input name="contact" maxlength="100"></label>
        <label class="wide">Address or comment<input name="address" maxlength="300"></label>
      </div>
    </section>
    <div class="row end reg-actions"><button type="button" id="rg-cancel">Cancel</button><button type="submit" class="primary">Register ONU</button></div>`;
  const dlg = $("#reg-dialog"), mode = form.elements.mode;
  mode.value = "onu_pppoe";
  if (it.model && [...form.elements.onu_type.options].some(o => o.value === it.model)) form.elements.onu_type.value = it.model;   // C6xx reports the ONU model
  const service = form.elements.service;
  let serviceUnchanged = true;
  service.oninput = () => { serviceUnchanged = false; };
  mode.onchange = () => {
    $$(".pp", form).forEach(l => l.hidden = mode.value !== "routing");
    $("#onu-pppoe-hint").hidden = mode.value !== "onu_pppoe";
    if (serviceUnchanged) service.value = mode.value === "bridge" ? "INT" : "PPPOE";
  };
  $("#rg-cancel").onclick = () => dlg.close();
  $("#rg-types").onclick = async ev => {
    const b = ev.target, sel = form.elements.onu_type, cur = sel.value; b.disabled = true;
    try {
      const r = await api(`/api/olts/${it.olt_id}/onu-types?live=1`);
      sel.innerHTML = typeOpts(r.rows); if ([...sel.options].some(o => o.value === cur)) sel.value = cur;
      toast(r.live_msg || "ONU type list updated", !/read/.test(r.live_msg || "read"));
    } catch (e) { toast(e.message, true); } finally { b.disabled = false; }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const v = {}; [...form.elements].forEach(el => { if (el.name) v[el.name] = el.value; });
    ["zone_id", "odb_id", "dl_profile_id", "ul_profile_id", "vlan"].forEach(k => v[k] = v[k] ? +v[k] : null);
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true; submit.textContent = "Processing…";
    const ok = await executeAction({action: "register_onu", olt_id: it.olt_id,
      params: {...v, slot: it.slot, pon: it.pon, sn: it.sn}, title: "ONU registration"});
    if (ok) {
      dlg.close();
      await scan();
    }
    else { submit.disabled = false; submit.textContent = "Register ONU"; }
  };
  dlg.showModal();
}
$("#tbl").onclick = e => {
  const b = e.target.closest("button[data-i]");
  if (!b) return;
  const item = ITEMS[+b.dataset.i];
  if (b.dataset.act === "check") {
    checkRegistered().then(() => {
      renderItems(ITEMS.length);
      $("#sn-match-error")?.remove();
      const sources = item.registered_sources || [];
      if (sources.length) openMove(item);
      else openRegister(item).catch(error => toast(error.message, true));
    }).catch(error => {
      matchError = error.message;
      toast(error.message, true);
    });
    return;
  }
  if (b.dataset.act === "move") openMove(item);
  else openRegister(item).catch(err => toast(err.message, true));
};

init().catch(e => toast(e.message, true));
