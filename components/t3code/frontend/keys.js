// Browser-local commands are outside T3's server-side command allowlist.
(() => {
  const storage = "homelab.sliderKeys.v1";
  const actions = ["Previous slider preset", "Next slider preset"];
  const defaults = ["Ctrl+Alt+ArrowDown", "Ctrl+Alt+ArrowUp"];
  function bindings() {
    try {
      const saved = JSON.parse(localStorage.getItem(storage));
      if (Array.isArray(saved) && saved.length === 2 && saved.every(k => typeof k === "string")) return saved;
    } catch { /* Use defaults if storage is unavailable. */ }
    return [...defaults];
  }
  function chord(e) {
    if (["Control", "Shift", "Alt", "Meta", "AltGraph"].includes(e.key)) return "";
    const key = e.code?.replace(/^(Key|Digit)(?=.$)/, "") || e.key;
    return [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Meta", key]
      .filter(Boolean).join("+");
  }
  function display(key) {
    let label = key.replace("ArrowUp", "↑").replace("ArrowDown", "↓");
    if (/Mac/.test(navigator.platform)) label = label.replace("Alt", "⌥").replace("Meta", "⌘");
    return label.split("+").join(" + ") || "Unbound";
  }

  let recording;
  function mount(input) {
    const section = document.createElement("section");
    section.className = "space-y-2.5";
    section.innerHTML = `<h3 class="text-sm font-medium">Composer · Slider presets</h3>
      <div class="rounded-xl border border-border"></div>
      <p class="text-xs text-muted-foreground" role="status"></p>`;
    const status = section.querySelector("p");
    const rows = actions.map((action, i) => {
      const row = document.createElement("div");
      row.className = "flex flex-wrap items-center gap-2 px-3 py-3 text-sm sm:px-4";
      row.innerHTML = `<span class="flex-1">${action}</span>
        <button type="button" class="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent" aria-label="Bind ${action}"></button>
        <button type="button" class="text-xs text-muted-foreground" aria-label="Clear ${action}">Clear</button>
        <button type="button" class="text-xs text-muted-foreground" aria-label="Reset ${action}">Reset</button>`;
      const [bind, clear, reset] = row.querySelectorAll("button");
      function finish(key) {
        recording = null;
        const keys = bindings();
        status.textContent = "Saved in this browser. Browser and system shortcuts may take priority.";
        if (key !== undefined) {
          if (key && key === keys[1-i]) status.textContent = "Already assigned to " + actions[1-i] + ".";
          else {
            keys[i] = key;
            try { localStorage.setItem(storage, JSON.stringify(keys)); }
            catch { status.textContent = "Unable to save in this browser."; }
          }
        }
        bind.textContent = display(bindings()[i]);
      }
      bind.onclick = () => {
        recording = { bind, finish };
        bind.focus();
        bind.textContent = "Press keys…";
        status.textContent = "Press a shortcut or Escape to cancel. Choose an unused combination.";
      };
      bind.onblur = () => { if (recording?.bind === bind) finish(); };
      clear.onclick = () => finish("");
      reset.onclick = () => finish(defaults[i]);
      finish();
      section.querySelector("div").append(row);
      return row;
    });
    function filter() {
      const query = input.value.toLowerCase().trim();
      rows.forEach((row,i) => {
        row.hidden = !("composer " + actions[i] + " " + display(bindings()[i])).toLowerCase().includes(query);
      });
      section.hidden = rows.every(row => row.hidden);
    }
    input.addEventListener("input", filter);
    input.closest("section").after(section);
    input.sliderSection = section;
    filter();
  }
  // The settings route is lazy-loaded and can be entered without opening a chat.
  new MutationObserver(() => {
    if (!location.pathname.includes("settings/keybindings")) return;
    const input = document.querySelector('input[aria-label="Search keybindings"]');
    if (input?.closest("section") && !input.sliderSection?.isConnected) mount(input);
  }).observe(document, { childList: true, subtree: true });

  window.addEventListener("keydown", e => {
    if (e.isComposing || e.defaultPrevented) return;
    const key = chord(e);
    if (recording?.bind === document.activeElement && recording) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.key === "Escape") recording.finish();
      else if (key) recording.finish(key);
      return;
    }
    if (!key || location.pathname.includes("/settings/")) return;
    const index = bindings().indexOf(key);
    if (index < 0 || document.querySelector('[role="dialog"]:not(.homelab-presets):not([hidden]),[role="menu"]:not([hidden])')) return;
    const target = e.target;
    if (target.closest(".xterm, select, textarea, input:not(.homelab-presets input[type=range])")) return;
    if (target.isContentEditable && (!target.closest(".tiptap,.ProseMirror") ||
        (!e.ctrlKey && !e.altKey && !e.metaKey && e.key.length === 1))) return;
    const hosts = [...document.querySelectorAll(".homelab-picker")].filter(h =>
      h.querySelector("[data-chat-provider-model-picker]")?.getClientRects().length);
    if (hosts.length !== 1) return;
    const step = new CustomEvent("homelab-step", { detail: index ? 1 : -1, cancelable: true });
    if (!hosts[0].dispatchEvent(step)) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
})();
