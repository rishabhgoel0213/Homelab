function homelabEffortOptions(effort, current, fallback) {
  if (!effort) return fallback;
  const options = current ?? fallback ?? [];
  return [...options.filter(o => o.id !== effort.id), effort];
}

// Only the composer calls this wrapper. Leave settings, shortcuts and multi-select native.
function homelabPicker(jsx, Picker, props) {
  const native = jsx(Picker, props);
  return jsx("span", {
    className: "homelab-picker",
    ref: node => {
      if (!node) return;
      node.pickerProps = props;
      const step = event => {
        const button = node.querySelector("[data-chat-provider-model-picker]");
        if (!button || props.disabled || props.selectedModels || props.open) return;
        const popup = node.sliderPopup;
        if (popup?.matches(":popover-open")) popup.stepPreset(event.detail);
        else if (!openHomelabPresets(node, button, event.detail)) return;
        event.preventDefault();
      };
      node.addEventListener("homelab-step", step);
      return () => node.removeEventListener("homelab-step", step);
    },
    onClickCapture(event) {
      const button = event.target.closest("[data-chat-provider-model-picker]");
      if (!button || !event.isTrusted || event.shiftKey || props.disabled ||
          props.selectedModels || button.getAttribute("aria-expanded") === "true") return;
      try {
        if (openHomelabPresets(event.currentTarget, button)) {
          event.stopPropagation();
          event.preventDefault();
        }
      } catch (error) {
        console.warn("Model presets unavailable, using T3 picker", error);
      }
    },
    children: native,
  });
}

function openHomelabPresets(host, button, direction = 0) {
  if (!HTMLElement.prototype.showPopover) return false;
  const props = () => host.pickerProps;
  const initial = props();
  const key = "homelab.modelPresets.v1:" + initial.environmentId;
  const entries = () => props().instanceEntries.filter(e =>
    e.enabled && !["disabled", "error"].includes(e.status) && e.installed !== false &&
    e.snapshot?.auth?.status !== "unauthenticated");
  const models = id => (props().modelOptionsByInstance.get(id) ?? []).filter(m => !m.isUnavailable);
  const catalog = entries().filter(e => models(e.instanceId).length);
  if (!catalog.length) return false;

  // Prefer T3's reasoning role. ACP providers can also report a native
  // option ID such as Antigravity's thought_level without a role.
  const effortIds = new Set([
    "reasoningeffort", "effort", "reasoning", "variant", "thinking", "thinkinglevel",
    "thinkingeffort", "thoughtlevel",
  ]);
  function descriptor(id, slug) {
    const entry = entries().find(e => e.instanceId === id);
    const model = entry?.snapshot?.models?.find(m => m.slug === slug);
    const selects = model?.capabilities?.optionDescriptors?.filter(d => d.type === "select") ?? [];
    return selects.find(d => d.role === "reasoning") ??
      selects.find(d => effortIds.has(d.id.replaceAll("_", "").toLowerCase()));
  }
  function effortChoice(stop) {
    return descriptor(stop.id, stop.model)?.options.find(o => o.id === stop.effort);
  }

  function reason(stop) {
    const p = props();
    const entry = entries().find(e => e.instanceId === stop.id);
    if (!entry || !models(stop.id).some(m => m.slug === stop.model))
      return "Unavailable. Edit this preset to choose another model.";
    if (stop.effort && !effortChoice(stop))
      return "Effort unavailable. Edit this preset to choose a supported level.";
    if (p.disabled || p.selectedModels) return "Model selection is currently locked.";
    if (p.lockedProvider && (p.lockedProvider !== entry.driverKind ||
        (p.lockedContinuationGroupKey && p.lockedContinuationGroupKey !== entry.continuationGroupKey)))
      return "This thread is locked to another harness. Use this preset in a new thread.";
    return p.getModelDisabledReason?.(stop.id, stop.model) || "";
  }

  // Seed only from the actual catalog. Never silently replace saved, missing models.
  const choices = catalog.flatMap(e => models(e.instanceId).filter(m => !m.isLegacy)
    .map(m => ({ id: e.instanceId, model: m.slug, driver: e.driverKind })));
  const active = s => s.id === initial.activeInstanceId && s.model === initial.model;
  const used = new Set();
  const defaults = [
    ["Instant", "antigravity", /flash|mini|luna/i],
    ["Medium", "claudeAgent", /sonnet|sol/i],
    ["High", "codex", /astra|terra/i],
    ["Extra High", "claudeAgent", /opus|pro|astra/i],
  ].map(([label, driver, match]) => {
    const remaining = choices.filter(c => !used.has(c));
    const pick = remaining.find(c => c.driver === driver && match.test(c.model)) ??
      remaining.find(c => match.test(c.model)) ?? remaining[0] ??
      choices.find(active) ?? choices[0];
    used.add(pick);
    return { label, id: pick?.id ?? initial.activeInstanceId, model: pick?.model ?? initial.model };
  });
  let stops = defaults;
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved?.length === 4 && saved.every(s => [s.label, s.id, s.model].every(v => typeof v === "string")))
      stops = saved;
  } catch { /* A blocked browser store still permits temporary selections. */ }

  const panel = document.createElement("div");
  panel.className = "homelab-presets";
  panel.popover = "auto";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Model presets");
  panel.innerHTML = `
    <button type="button" class="preset-name" aria-expanded="false"></button>
    <div class="rail">
      <div class="ticks" aria-hidden="true"><i></i><i></i><i></i><i></i></div>
      <input type="range" min="0" max="3" step="1" aria-label="Model preset">
    </div>
    <div role="status"></div>
    <div class="editor" hidden>
      <label>Label<input type="text" maxlength="24"></label>
      <label>Harness<select class="provider"></select></label>
      <label>Model<select class="model"></select></label>
      <label>Effort<select class="effort"></select></label>
      <div class="actions">
        <button type="button" class="all">All models</button>
        <button type="button" class="cancel">Cancel</button>
        <button type="button" class="save">Save</button>
      </div>
    </div>`;
  const el = selector => panel.querySelector(selector);
  const slider = el("input[type=range]");
  const title = el(".preset-name");
  const status = el("[role=status]");
  const editor = el(".editor");
  const name = el("input[type=text]");
  const provider = el(".provider");
  const model = el(".model");
  const effort = el(".effort");
  const current = () => stops[slider.valueAsNumber];
  let last;
  try { last = Number(sessionStorage.getItem(key + ".last")); } catch { /* Optional hint. */ }
  const traits = initial.effortColumn?.props?.traits;
  const matches = s => {
    if (!active(s)) return false;
    if (!s.effort) return true;
    const d = descriptor(s.id, s.model);
    if (!d) return false;
    const value = traits?.modelOptions?.find(o => o.id === d.id)?.value ??
      traits?.reportedModelSelection?.options?.find(o => o.id === d.id)?.value ??
      d.currentValue ?? d.options.find(o => o.isDefault)?.id;
    return s.effort === value;
  };
  const exact = stops.findIndex(s => s.effort && matches(s));
  const matched = stops[last] && matches(stops[last]) ? last : exact >= 0 ? exact : stops.findIndex(matches);
  slider.value = Math.max(0, matched);

  // Keep the rail still when the selected model changes the trigger width.
  let anchorLeft = button.getBoundingClientRect().left;
  function reposition() {
    anchorLeft = button.getBoundingClientRect().left;
    position();
  }
  function position() {
    const rect = button.getBoundingClientRect();
    const width = panel.offsetWidth;
    const height = panel.offsetHeight;
    const top = rect.top >= height + 10 ? rect.top - height - 8 : rect.bottom + 8;
    panel.style.left = Math.max(10, Math.min(anchorLeft, innerWidth - width - 10)) + "px";
    panel.style.top = Math.max(10, Math.min(top, innerHeight - height - 10)) + "px";
  }
  function draw() {
    const s = current();
    const n = slider.valueAsNumber;
    const entry = entries().find(e => e.instanceId === s.id);
    const description = (entry?.displayName ?? s.id) + " · " + s.model +
      (s.effort ? " · " + (effortChoice(s)?.label ?? s.effort) : "");
    title.textContent = s.label;
    title.setAttribute("aria-label", "Edit " + s.label + " preset");
    title.title = "Edit preset · " + description;
    slider.setAttribute("aria-valuetext", s.label + " · " + description);
    el(".rail").style.setProperty("--homelab-progress", "calc(" + n * 100 / 3 + "% + " + (13 - n * 26 / 3) + "px)");
    panel.querySelectorAll(".ticks i").forEach((tick, i) => {
      tick.classList.toggle("past", i < n);
      tick.classList.toggle("locked", !!reason(stops[i]));
    });
    status.textContent = reason(s);
    position();
  }
  function select() {
    const s = current();
    status.textContent = reason(s);
    if (!status.textContent) {
      try { sessionStorage.setItem(key + ".last", slider.value); } catch { /* Optional hint. */ }
      const homelabEffort = s.effort
        ? { id: descriptor(s.id, s.model).id, value: s.effort }
        : undefined;
      props().onInstanceModelChange(s.id, s.model, { homelabEffort, focusComposer: false });
      if (!automatic) slider.focus({ preventScroll: true });
    } else position();
  }
  function fillModels() {
    model.replaceChildren(...models(provider.value).map(m => new Option(m.name || m.slug, m.slug)));
  }
  function fillEfforts(value) {
    const levels = descriptor(provider.value, model.value)?.options ?? [];
    effort.replaceChildren(new Option("Use T3 setting", ""),
      ...levels.map(o => new Option(o.label || o.id, o.id)));
    effort.disabled = !levels.length;
    if (levels.some(o => o.id === value)) effort.value = value;
  }
  function edit(open) {
    editor.hidden = !open;
    title.setAttribute("aria-expanded", String(open));
    if (open) {
      const s = current();
      name.value = s.label;
      provider.replaceChildren(...catalog.map(e => new Option(e.displayName || e.instanceId, e.instanceId)));
      if (catalog.some(e => e.instanceId === s.id)) provider.value = s.id;
      fillModels();
      if (models(provider.value).some(m => m.slug === s.model)) model.value = s.model;
      fillEfforts(s.effort);
    }
    position();
  }
  title.onclick = () => edit(editor.hidden);
  provider.onchange = () => { fillModels(); fillEfforts(); };
  model.onchange = () => fillEfforts();
  el(".cancel").onclick = () => edit(false);
  el(".all").onclick = () => { panel.hidePopover(); button.click(); };
  el(".save").onclick = () => {
    if (!model.value) return;
    stops[slider.valueAsNumber] = { label: name.value.trim() || current().label, id: provider.value, model: model.value, effort: effort.value || undefined };
    try { localStorage.setItem(key, JSON.stringify(stops)); }
    catch { status.textContent = "Browser storage is blocked. Preset could not be saved."; return; }
    edit(false);
    draw();
    select();
  };
  slider.oninput = () => { draw(); if (!editor.hidden) edit(true); };
  // Preview while dragging. Only commit on release, never switch through intermediate harnesses.
  slider.onclick = () => { if (editor.hidden) select(); };
  slider.onkeydown = event => {
    if (event.key === "Enter" && editor.hidden) { event.preventDefault(); select(); }
  };
  let automatic = !!direction;
  let timer;
  panel.onpointerdown = () => { automatic = false; clearTimeout(timer); };
  panel.stepPreset = delta => {
    if (!editor.hidden) return;
    let next = slider.valueAsNumber + delta;
    while (stops[next] && reason(stops[next])) next += delta;
    if (stops[next]) {
      slider.value = next;
      draw();
      select();
    }
    if (automatic) {
      clearTimeout(timer);
      timer = setTimeout(() => panel.hidePopover(), 1100);
    }
  };
  host.sliderPopup = panel;
  document.body.append(panel);
  const observer = new ResizeObserver(() => {
    if (!button.isConnected) panel.hidePopover();
    else position();
  });
  panel.ontoggle = () => {
    if (!panel.matches(":popover-open")) {
      clearTimeout(timer);
      if (host.sliderPopup === panel) delete host.sliderPopup;
      observer.disconnect();
      window.removeEventListener("resize", reposition);
      panel.remove();
    }
  };
  panel.showPopover();
  observer.observe(button);
  observer.observe(panel);
  window.addEventListener("resize", reposition);
  draw();
  panel.classList.add("ready");
  if (matched < 0 && !status.textContent) status.textContent = "Current model is outside these presets.";
  if (automatic) panel.stepPreset(direction);
  else slider.focus({ preventScroll: true });
  return true;
}
