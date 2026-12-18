const profile = document.querySelector("#profile");
function showRules() {
  for (const section of document.querySelectorAll("[data-profile]")) {
    section.hidden = section.dataset.profile !== profile.value;
  }
}
profile?.addEventListener("change", showRules);
if (profile) showRules();

const form = document.querySelector(".setup");
const submit = form?.querySelector("button");
form?.addEventListener("submit", () => {
  submit.disabled = true;
  submit.setAttribute("aria-busy", "true");
});
window.addEventListener("pageshow", () => {
  if (submit?.hasAttribute("aria-busy")) {
    submit.disabled = false;
    submit.removeAttribute("aria-busy");
  }
  if (profile) showRules();
});

// Keep the first dialog mounted while the PR is open. Its scroll position
// and the expanded group on the page survive both Back and native Escape.
const openers = new WeakMap();
document.addEventListener("htmx:beforeRequest", ({ detail }) => {
  const { target, elt } = detail;
  if (!(target instanceof HTMLDialogElement)) return;
  openers.set(target, elt);
  elt.closest("dialog, main").querySelector(".feedback").textContent = "Загрузка…";
});

document.addEventListener("htmx:afterSwap", ({ detail }) => {
  const dialog = detail.target;
  const opener = openers.get(dialog);
  if (!opener?.isConnected) return;
  const parent = opener.closest("dialog, main");
  parent.querySelector(".feedback").textContent = "";
  if (parent.matches("dialog:not([open])")) return;
  dialog.showModal();
  dialog.scrollTop = 0;
});

function panelError({ detail }) {
  const opener = openers.get(detail.target);
  if (!opener?.isConnected) return;
  opener.closest("dialog, main").querySelector(".feedback").textContent =
    "Не удалось открыть данные. Обновите страницу и повторите попытку.";
}
document.addEventListener("htmx:responseError", panelError);
document.addEventListener("htmx:sendError", panelError);

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target.closest("[data-close]")) {
      event.preventDefault();
      dialog.close();
    }
  });
  dialog.addEventListener("close", () => {
    openers.get(dialog)?.focus({ preventScroll: true });
    openers.delete(dialog);
  });
}
