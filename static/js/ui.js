// Generic Bootstrap modal helper.

export function openModal({ title, body, okText = "确定", onOk, size = "", dismissible = true, danger = false }) {
  const root = document.getElementById("modal-root");
  const modalEl = document.createElement("div");
  modalEl.className = "modal fade";
  modalEl.tabIndex = -1;
  modalEl.innerHTML = `
    <div class="modal-dialog ${size}">
      <div class="modal-content">
        <div class="modal-header py-2">
          <h6 class="modal-title"></h6>
          ${dismissible ? '<button type="button" class="btn-close" data-bs-dismiss="modal"></button>' : ""}
        </div>
        <div class="modal-body"></div>
        <div class="modal-footer py-2">
          <button type="button" class="btn btn-secondary btn-sm" data-bs-dismiss="modal">取消</button>
          <button type="button" class="btn btn-sm ${danger ? "btn-danger" : "btn-primary"}" id="modal-ok"></button>
        </div>
      </div>
    </div>`;
  // Titles and button labels are text: never let a caller inject markup here.
  modalEl.querySelector(".modal-title").textContent = title;
  modalEl.querySelector("#modal-ok").textContent = okText;
  root.append(modalEl);
  const bodyEl = modalEl.querySelector(".modal-body");
  bodyEl.append(body);
  const bsModal = new bootstrap.Modal(modalEl, { backdrop: dismissible ? true : "static", keyboard: dismissible });
  bsModal.show();

  return new Promise((resolve) => {
    let done = false;
    const finish = (val) => {
      if (done) return;
      done = true;
      bsModal.hide();
      modalEl.addEventListener("hidden.bs.modal", () => modalEl.remove(), { once: true });
      resolve(val);
    };
    modalEl.querySelector("#modal-ok").onclick = async () => {
      try {
        const result = onOk ? await onOk(bodyEl) : true;
        if (result !== false) finish(result ?? true);
      } catch (err) {
        const errBox = bodyEl.querySelector(".modal-error");
        if (errBox) {
          errBox.textContent = err.message;
          errBox.classList.remove("d-none");
        } else {
          alert(err.message);
        }
      }
    };
    if (dismissible) {
      modalEl.addEventListener("hidden.bs.modal", () => finish(null), { once: true });
    }
  });
}

export function modalErrorBox() {
  const div = document.createElement("div");
  div.className = "modal-error alert alert-danger d-none py-1 small";
  return div;
}
