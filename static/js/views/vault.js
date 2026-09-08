// Vault unlock modal (used when vault badge is clicked).

import { openModal, modalErrorBox } from "../ui.js";
import { el } from "../common.js";

export function openVaultModal(onUnlock) {
  const err = modalErrorBox();
  const input = el("input", { type: "password", class: "form-control", placeholder: "输入主密码", autocomplete: "current-password" });
  const body = el("div", {},
    el("p", { class: "small text-secondary mb-2" }, "凭据库已锁定。输入主密码以解密远程服务器凭据。"),
    err,
    input,
  );
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.getElementById("modal-ok").click();
  });
  setTimeout(() => input.focus(), 150);
  return openModal({
    title: "解锁凭据库",
    body,
    okText: "解锁",
    onOk: async () => {
      if (!input.value) { err.textContent = "请输入主密码"; err.classList.remove("d-none"); return false; }
      await onUnlock(input.value);
    },
  });
}
