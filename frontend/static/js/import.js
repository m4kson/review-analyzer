(() => {
  const repository = document.querySelector("#repository");
  repository?.addEventListener("input", () => {
    document.querySelector("#branch").value = "";
    document.querySelector("#branches").replaceChildren();
    document.querySelector(".gh-notice")?.replaceChildren();
  });
  const modal = document.querySelector("#github-token");
  if (!modal) return;
  const secret = modal.querySelector("#pat");
  const tokenForm = modal.querySelector("form");
  const message = modal.querySelector(".token-feedback");
  let opener;
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-open-token]");
    if (!button) return;
    opener = button;
    message.textContent = "";
    modal.showModal();
  });
  modal.addEventListener("close", () => {
    secret.value = "";
    opener?.focus();
  });
  tokenForm.addEventListener("submit", async event => {
    event.preventDefault();
    const action = event.submitter?.value || "check";
    if (action === "check" && !secret.value.trim()) {
      message.textContent = "Введите токен.";
      return;
    }
    const body = JSON.stringify({action, token: secret.value});
    secret.value = "";
    message.textContent = "Проверяем подключение…";
    const buttons = tokenForm.querySelectorAll("button");
    buttons.forEach(b => b.disabled = true);
    try {
      const response = await fetch(tokenForm.dataset.url, {
        method: "POST", cache: "no-store", redirect: "error", credentials: "same-origin",
        headers: {"Content-Type": "application/json"}, body,
      });
      const result = await response.json();
      message.textContent = result.message;
      if (!response.ok) return;
      if (!result.saved) {
        message.textContent += " Можно сохранить без повторного ввода в течение 5 минут.";
        return;
      }
      const mode = document.querySelector("#connection-mode");
      if (!mode) {
        location.reload();
        return;
      }
      mode.querySelector("[value=personal]").disabled = false;
      mode.value = "personal";
      document.querySelector("#connection-info").textContent = result.message;
      opener.textContent = "Заменить токен";
      modal.close();
    } catch {
      message.textContent = "Проверка не завершена. Введите токен повторно.";
    } finally {
      buttons.forEach(b => b.disabled = false);
    }
  });
  const enableRetry = () => {
    const button = document.querySelector("[data-retry]");
    if (!button) return;
    const remaining = Date.parse(button.dataset.retry) - Date.now();
    if (remaining > 0) setTimeout(enableRetry, Math.min(remaining + 100, 60000));
    else button.disabled = false;
  };
  document.addEventListener("htmx:afterSwap", enableRetry);
  enableRetry();
})();
