// Reusable searchable single/multi select ("picker") control.
//
// Dependency-free, Bootstrap-styled, and used wherever the UI must choose
// instances, users or other entities. Features:
//   * single or multiple selection
//   * live search across label + sublabel
//   * chips for multi-select values, clear-this-value on each chip
//   * "select all (filtered)" / "clear" toolbar for multi mode
//   * keyboard: ArrowUp/ArrowDown/Enter/Escape
//   * click-outside closes, disabled state, programmatic API
//
// Usage:
//   const picker = createPicker({
//     items: [{ value: 1, label: "web-01", sublabel: "i-86f2… · 192.168.10.11" }],
//     value: [1],
//     multiple: true,
//     placeholder: "选择实例…",
//     onChange: (next) => console.log(next),
//   });
//   container.append(picker.el);
//   picker.getValue();  // [1]  (single mode: scalar or null)

let pickerSeq = 0;

export function createPicker(options = {}) {
  const cfg = {
    items: [],
    value: options.multiple ? [] : null,
    multiple: false,
    placeholder: "请选择",
    searchPlaceholder: "搜索…",
    emptyText: "无可选项",
    disabled: false,
    onChange: null,
    ...options,
  };

  const id = `ld-picker-${++pickerSeq}`;
  const state = {
    items: [],
    multiple: !!cfg.multiple,
    disabled: !!cfg.disabled,
    open: false,
    query: "",
    activeIndex: -1,
    selected: cfg.multiple ? new Set() : null,
  };

  /* ---------------- DOM ---------------- */
  const root = document.createElement("div");
  root.className = "ld-picker";
  root.innerHTML = `
    <button type="button" class="ld-picker-control" aria-haspopup="listbox" aria-expanded="false">
      <span class="ld-picker-values"></span>
      <span class="ld-picker-caret"><i class="bi bi-chevron-expand"></i></span>
    </button>
    <div class="ld-picker-panel" hidden>
      <div class="ld-picker-search">
        <i class="bi bi-search"></i>
        <input type="text" class="ld-picker-input form-control form-control-sm"
               placeholder="${escapeAttr(cfg.searchPlaceholder)}" autocomplete="off">
      </div>
      <div class="ld-picker-toolbar">
        <button type="button" class="btn btn-link btn-sm p-0" data-picker-all>全选</button>
        <button type="button" class="btn btn-link btn-sm p-0" data-picker-none>清空</button>
        <span class="ms-auto text-secondary small" data-picker-count></span>
      </div>
      <div class="ld-picker-options" role="listbox" aria-multiselectable="${state.multiple}"></div>
      <div class="ld-picker-empty small text-secondary" hidden></div>
    </div>`;

  const control = root.querySelector(".ld-picker-control");
  const valuesEl = root.querySelector(".ld-picker-values");
  const panel = root.querySelector(".ld-picker-panel");
  const searchInput = root.querySelector(".ld-picker-input");
  const optionsEl = root.querySelector(".ld-picker-options");
  const emptyEl = root.querySelector(".ld-picker-empty");
  const countEl = root.querySelector("[data-picker-count]");
  const allBtn = root.querySelector("[data-picker-all]");
  const noneBtn = root.querySelector("[data-picker-none]");

  /* ---------------- helpers ---------------- */

  function escapeAttr(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function normalizeItems(items) {
    return (items || []).map((item) => ({
      value: item.value,
      label: String(item.label ?? item.value ?? ""),
      sublabel: item.sublabel ? String(item.sublabel) : "",
      disabled: !!item.disabled,
    }));
  }

  function isSelected(value) {
    return state.multiple ? state.selected.has(value) : state.selected === value;
  }

  function filteredItems() {
    const q = state.query.trim().toLowerCase();
    if (!q) return state.items;
    return state.items.filter((it) =>
      it.label.toLowerCase().includes(q) || it.sublabel.toLowerCase().includes(q)
    );
  }

  function getSelectedValue() {
    if (!state.multiple) return state.selected;
    return [...state.selected];
  }

  function emit() {
    if (typeof cfg.onChange === "function") {
      cfg.onChange(getSelectedValue());
    }
  }

  /* ---------------- rendering ---------------- */

  function selectedLabels() {
    const map = new Map(state.items.map((it) => [it.value, it]));
    const chosen = state.multiple ? [...state.selected] : (state.selected == null ? [] : [state.selected]);
    return chosen.map((v) => map.get(v)).filter(Boolean);
  }

  function renderValues() {
    const chosen = selectedLabels();
    valuesEl.innerHTML = "";
    if (!chosen.length) {
      valuesEl.append(elSpan("ld-picker-placeholder", cfg.placeholder));
      return;
    }
    if (!state.multiple) {
      valuesEl.append(elSpan("ld-picker-single", chosen[0].label));
      return;
    }
    for (const item of chosen) {
      const chip = document.createElement("span");
      chip.className = "ld-picker-chip";
      chip.title = item.sublabel || item.label;
      chip.append(document.createTextNode(item.label));
      if (!state.disabled) {
        const x = document.createElement("button");
        x.type = "button";
        x.className = "ld-picker-chip-x";
        x.setAttribute("aria-label", `移除 ${item.label}`);
        x.innerHTML = '<i class="bi bi-x"></i>';
        x.addEventListener("click", (e) => {
          e.stopPropagation();
          toggleValue(item.value, true);
        });
        chip.append(x);
      }
      valuesEl.append(chip);
    }
  }

  function elSpan(className, text) {
    const s = document.createElement("span");
    s.className = className;
    s.textContent = text;
    return s;
  }

  function renderOptions() {
    const items = filteredItems();
    optionsEl.innerHTML = "";
    countEl.textContent = state.multiple
      ? `${state.selected.size}/${state.items.length}`
      : (state.items.length ? `共 ${state.items.length} 项` : "");

    if (!state.items.length || !items.length) {
      emptyEl.hidden = false;
      emptyEl.textContent = state.items.length ? "没有匹配的选项" : cfg.emptyText;
      allBtn.disabled = true;
      noneBtn.disabled = true;
      state.activeIndex = -1;
      return;
    }
    emptyEl.hidden = true;
    allBtn.disabled = false;
    noneBtn.disabled = (state.multiple ? state.selected.size : (state.selected == null ? 0 : 1)) === 0;
    if (state.activeIndex >= items.length) state.activeIndex = items.length - 1;

    items.forEach((item, index) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = `ld-picker-option${isSelected(item.value) ? " selected" : ""}${
        index === state.activeIndex ? " active" : ""
      }${item.disabled ? " disabled" : ""}`;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(isSelected(item.value)));
      row.dataset.value = String(item.value);
      if (item.disabled) row.disabled = true;

      const check = document.createElement("i");
      check.className = `bi ${isSelected(item.value) ? "bi-check2-square" : "bi-square"} ld-picker-check`;
      const text = document.createElement("span");
      text.className = "ld-picker-option-text";
      const label = document.createElement("span");
      label.className = "ld-picker-option-label";
      label.textContent = item.label;
      text.append(label);
      if (item.sublabel) {
        const sub = document.createElement("span");
        sub.className = "ld-picker-option-sublabel";
        sub.textContent = item.sublabel;
        text.append(sub);
      }
      row.append(check, text);

      row.addEventListener("click", (e) => {
        e.stopPropagation();
        if (item.disabled || state.disabled) return;
        toggleValue(item.value, false);
        if (!state.multiple) close();
        searchInput.focus();
      });
      row.addEventListener("mousemove", () => {
        if (state.activeIndex !== index) {
          state.activeIndex = index;
          optionsEl.querySelectorAll(".ld-picker-option.active").forEach((n) => n.classList.remove("active"));
          row.classList.add("active");
        }
      });
      optionsEl.append(row);
    });
  }

  function renderAll() {
    renderValues();
    renderOptions();
    control.disabled = state.disabled;
    root.classList.toggle("disabled", state.disabled);
  }

  /* ---------------- interaction ---------------- */

  function toggleValue(value, forceRemove) {
    if (state.multiple) {
      if (state.selected.has(value)) {
        state.selected.delete(value);
      } else if (!forceRemove) {
        state.selected.add(value);
      }
    } else {
      state.selected = forceRemove ? null : value;
      if (forceRemove) state.selected = null;
    }
    renderAll();
    emit();
  }

  function positionPanel() {
    if (!state.open) return;
    const rect = control.getBoundingClientRect();
    const gap = 4;
    const panelH = panel.offsetHeight || 280;
    let top = rect.bottom + gap;
    if (top + panelH > window.innerHeight - 8) {
      top = Math.max(8, rect.top - panelH - gap);
    }
    const width = Math.min(Math.max(rect.width, 220), window.innerWidth - 16);
    panel.style.left = `${Math.round(Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)))}px`;
    panel.style.width = `${Math.round(width)}px`;
    panel.style.top = `${Math.round(top)}px`;
  }

  function open() {
    if (state.disabled || state.open) return;
    state.open = true;
    panel.hidden = false;
    control.setAttribute("aria-expanded", "true");
    root.classList.add("open");
    searchInput.value = "";
    state.query = "";
    state.activeIndex = -1;
    renderOptions();
    positionPanel();
    requestAnimationFrame(() => searchInput.focus());
  }

  function close() {
    if (!state.open) return;
    state.open = false;
    panel.hidden = true;
    control.setAttribute("aria-expanded", "false");
    root.classList.remove("open");
  }

  function toggleOpen() {
    if (state.open) close();
    else open();
  }

  control.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleOpen();
  });
  document.addEventListener("pointerdown", onDocumentPointerDown);
  function onDocumentPointerDown(e) {
    if (!root.contains(e.target)) close();
  }

  function onScrollCapture() {
    if (state.open) positionPanel();
  }
  window.addEventListener("resize", positionPanel);
  document.addEventListener("scroll", onScrollCapture, true);

  searchInput.addEventListener("input", () => {
    state.query = searchInput.value;
    state.activeIndex = -1;
    renderOptions();
    positionPanel();
  });

  searchInput.addEventListener("keydown", (e) => {
    const items = filteredItems();
    if (e.key === "Escape") {
      e.preventDefault();
      close();
      control.focus();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!items.length) return;
      state.activeIndex = Math.min(state.activeIndex + 1, items.length - 1);
      renderOptions();
      scrollActiveIntoView();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (!items.length) return;
      state.activeIndex = Math.max(state.activeIndex - 1, 0);
      renderOptions();
      scrollActiveIntoView();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const item = items[state.activeIndex];
      if (item && !item.disabled) {
        toggleValue(item.value, false);
        if (!state.multiple) close();
      }
    }
  });

  function scrollActiveIntoView() {
    const active = optionsEl.querySelector(".ld-picker-option.active");
    if (active) active.scrollIntoView({ block: "nearest" });
  }

  allBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!state.multiple) return;
    for (const item of filteredItems()) {
      if (!item.disabled) state.selected.add(item.value);
    }
    renderAll();
    emit();
    searchInput.focus();
  });

  noneBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.multiple) state.selected.clear();
    else state.selected = null;
    renderAll();
    emit();
    searchInput.focus();
  });

  if (!state.multiple) allBtn.remove();

  /* ---------------- public API ---------------- */

  const api = {
    el: root,
    getValue() {
      return getSelectedValue();
    },
    setValue(next) {
      if (state.multiple) {
        state.selected = new Set(Array.isArray(next) ? next : []);
      } else {
        state.selected = next == null ? null : next;
      }
      renderAll();
    },
    setItems(items) {
      state.items = normalizeItems(items);
      // Drop selections whose values no longer exist.
      if (state.multiple) {
        const valid = new Set(state.items.map((it) => it.value));
        for (const value of [...state.selected]) {
          if (!valid.has(value)) state.selected.delete(value);
        }
      } else if (state.selected != null) {
        if (!state.items.some((it) => it.value === state.selected)) state.selected = null;
      }
      renderAll();
    },
    setDisabled(disabled) {
      state.disabled = !!disabled;
      if (state.disabled) close();
      renderAll();
    },
    open,
    close,
    focus() {
      control.focus();
    },
    destroy() {
      document.removeEventListener("pointerdown", onDocumentPointerDown);
      window.removeEventListener("resize", positionPanel);
      document.removeEventListener("scroll", onScrollCapture, true);
      root.remove();
    },
  };

  state.items = normalizeItems(cfg.items);
  if (cfg.multiple) {
    const incoming = Array.isArray(cfg.value) ? cfg.value : (cfg.value == null ? [] : [cfg.value]);
    state.selected = new Set(incoming);
  } else {
    state.selected = cfg.value == null ? null : cfg.value;
  }
  renderAll();
  return api;
}
