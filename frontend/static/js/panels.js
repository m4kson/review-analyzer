const form = document.querySelector(".setup");
const submit = form?.querySelector(".launch [type=submit]");
form?.addEventListener("submit", () => {
  submit.disabled = true;
  submit.setAttribute("aria-busy", "true");
});
window.addEventListener("pageshow", () => {
  if (submit?.hasAttribute("aria-busy")) {
    submit.disabled = false;
    submit.removeAttribute("aria-busy");
  }
});

// The list itself is a normal GET. Only the two nested dialogs use HTMX.
// The URL names the selected rows. History state keeps the viewport for each entry.
const cardPanel = document.querySelector("#pr-panel");
const metricPanel = document.querySelector("#metric-panel");
if (cardPanel) {
  const groups = [...document.querySelectorAll("#index details")];
  const table = document.querySelector(".pr-scroll, .indices .scroll");
  const filters = document.querySelector("#filter-metrics");
  const openers = new WeakMap();
  const url = () => new URL(location.href);
  const position = () => ({
    y: window.scrollY, left: table?.scrollLeft,
    groups: groups.map(group => group.open),
    metricY: metricPanel?.scrollTop, prY: cardPanel.scrollTop,
    focus: document.activeElement?.id,
    filters: filters && Object.fromEntries(new FormData(filters)),
    expanded: filters?.parentElement.open,
  });
  const remember = () => history.replaceState({...history.state, view: position()}, "");
  history.scrollRestoration = "manual";

  // Carry only UI state across the registry's server-rendered filter/page links.
  // Never read a return URL from the query string or from browser storage.
  const back = document.querySelector("[data-metric-return]");
  function storageKey(path, code, via) {
    return "review:" + path + ":" + code + ":" + via;
  }
  function storedView(path, code, via) {
    if (!via) return;
    try {
      return JSON.parse(sessionStorage.getItem(storageKey(path, code, via)));
    } catch { return null; }
  }
  if (back) {
    const target = new URL(back.href);
    const via = url().searchParams.get("via");
    const saved = storedView(target.pathname, back.dataset.metricReturn, via);
    if (saved) {
      target.searchParams.set("via", via);
      target.hash = saved.tab;
      back.href = target;
    }
  }
  document.addEventListener("click", event => {
    const link = event.target.closest("a.show-pr");
    if (link && metricPanel?.open) {
      const target = new URL(link.href);
      const via = crypto.randomUUID().slice(0, 8);
      const tab = document.querySelector("#index:not([hidden])")
        ? "index" : location.hash === "#missing" ? "missing" : "metrics";
      try {
        sessionStorage.setItem(storageKey(location.pathname, target.searchParams.get("metric"), via),
          JSON.stringify({...position(), tab, focus: link.id}));
        target.searchParams.set("via", via);
        link.href = target;
      } catch { /* The server-provided link still returns to the metric. */ }
    }
    const action = event.target.closest(".participant");
    if (action) {
      event.preventDefault();
      document.getElementById(action.hash.slice(1))?.scrollIntoView();
    }
  });

  function closePanel(dialog) {
    if (history.state?.pushed === dialog.id) {
      history.back();
    } else {
      // A pasted URL has no parent history entry in this tab.
      const target = url();
      target.searchParams.delete(dialog === cardPanel ? "pr" : "panel");
      if (dialog === metricPanel) target.searchParams.delete("via");
      history.replaceState({view: position()}, "", target);
      restore();
    }
  }
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("cancel", event => {
      event.preventDefault();
      closePanel(dialog);
    });
    dialog.addEventListener("click", event => {
      if (event.target.closest("[data-close]")) {
        event.preventDefault();
        closePanel(dialog);
      }
    });
  }

  // Reopen only through an existing link rendered for this run, in parent-first order.
  let restoring = null;
  function restore() {
    const params = url().searchParams;
    const metric = params.get("panel");
    const number = params.get("pr");
    const saved = history.state?.view || storedView(location.pathname, metric, params.get("via"));
    const onIndex = document.querySelector("#index:not([hidden])");
    const source = metric && document.getElementById((onIndex ? "index-" : "") + metric);
    if (saved) {
      if (filters && saved.filters) {
        for (const field of ["term", "group", "status"]) filters.elements[field].value = saved.filters[field];
        filters.parentElement.open = saved.expanded;
        filters.dispatchEvent(new Event("input"));
      }
      groups.forEach((g, i) => { g.open = saved.groups[i]; });
      if (table) table.scrollLeft = saved.left || 0;
      window.scrollTo(0, saved.y);
    }
    for (const dialog of [cardPanel, metricPanel]) {
      if (!dialog) continue;
      const link = openers.get(dialog);
      const wanted = dialog === cardPanel ? number && "pr-" + number : source?.id;
      if (dialog.open && link?.id !== wanted) {
        dialog.close();
        link?.setAttribute("aria-expanded", "false");
        link?.focus({preventScroll: true});
      }
    }
    if (source?.matches('[hx-target="#metric-panel"]') && !metricPanel.open) {
      const group = source.closest("details");
      if (group) group.open = true;
      restoring = source;
      source.click();
      return;
    }
    if (metricPanel?.open && saved) metricPanel.scrollTop = saved.metricY || 0;
    const pr = number && document.getElementById("pr-" + number);
    if (pr && pr.matches('[hx-target="#pr-panel"]') && !cardPanel.open && (!metricPanel || metricPanel.open)) {
      restoring = pr;
      pr.click();
      return;
    }
    if (cardPanel.open && saved) cardPanel.scrollTop = saved.prY || 0;
    if (saved?.focus) document.getElementById(saved.focus)?.focus({preventScroll: true});
  }
  window.addEventListener("pagehide", remember);
  window.addEventListener("pageshow", restore);
  window.addEventListener("popstate", restore);

  document.addEventListener("htmx:beforeRequest", ({detail: {target, elt}}) => {
    if (!(target instanceof HTMLDialogElement)) return;
    if (restoring !== elt) remember();
    openers.set(target, elt);
    elt.closest("dialog, main").querySelector(".feedback").textContent = "Загрузка…";
  });

  document.addEventListener("htmx:afterSettle", ({detail: {target: dialog, requestConfig}}) => {
    const opener = openers.get(dialog);
    if (!opener?.isConnected || opener !== requestConfig.elt) return;
    const parent = opener.closest("dialog, main");
    parent.querySelector(".feedback").textContent = "";
    if (parent.matches("dialog:not([open])")) return;
    if (restoring !== opener) {
      const target = url();
      if (dialog === metricPanel) target.searchParams.set("panel", opener.id.replace(/^index-/, ""));
      else target.searchParams.set("pr", opener.id.replace(/^pr-/, ""));
      history.pushState({pushed: dialog.id, view: {...position(), focus: null, prY: 0}}, "", target);
    }
    opener.setAttribute("aria-expanded", "true");
    dialog.showModal();
    dialog.scrollTop = 0;
    if (restoring === opener) {
      restoring = null;
      restore();
    }
  });

  function panelError({detail}) {
    const opener = openers.get(detail.target);
    if (!opener?.isConnected) return;
    restoring = null;
    opener.closest("dialog, main").querySelector(".feedback").textContent =
      "Не удалось открыть данные. Обновите страницу и повторите попытку.";
  }
  document.addEventListener("htmx:responseError", panelError);
  document.addEventListener("htmx:sendError", panelError);
}
