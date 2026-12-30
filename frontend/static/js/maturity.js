const editor = document.querySelector(".editor");
if (editor) {
  const editLink = document.querySelector(".edit-link");
  const syncEditor = () => {
    editLink.setAttribute("aria-expanded", String(editor.open));
    editor.hidden = !editor.open;
  };
  editLink.hidden = false;
  editLink.addEventListener("click", () => {
    editor.open = !editor.open;
    syncEditor();
    if (editor.open) {
      editor.querySelector("summary").focus({preventScroll: true});
      editor.scrollIntoView({block: "start"});
    }
  });
  editor.addEventListener("toggle", () => {
    if (!editor.open && editor.contains(document.activeElement)) editLink.focus();
    syncEditor();
  });
  syncEditor();
  const selector = document.querySelector("#profile");
  selector.addEventListener("change", () => {
    if (selector.form.hasAttribute("data-github")) {
      selector.form.requestSubmit(selector.form.querySelector("[value=profile]"));
      return;
    }
    const params = new URLSearchParams({profile_version_id: selector.value});
    const origin = selector.form.elements.namedItem("compare_a");
    if (origin) params.set("compare_a", origin.value);
    const snapshot = document.querySelector("[name=snapshot_id]:checked");
    if (snapshot) params.set("snapshot_id", snapshot.value);
    location.assign("?" + params);
  });
  const changed = () => {
    document.querySelector("#changed").hidden = false;
    document.querySelector("#launch-label").textContent = "Сохранить версию и рассчитать";
  };
  editor.addEventListener("input", changed);
  if (editor.querySelector(".field-error")) {
    changed();
    editor.querySelector('[aria-invalid="true"]')?.focus();
  }
  for (const select of editor.querySelectorAll("[data-kind]")) {
    select.addEventListener("change", () => {
      for (const label of select.closest("tr").querySelectorAll("[data-limit]")) {
        label.hidden = !select.selectedOptions[0].dataset.bounds.includes(label.dataset.limit);
      }
    });
  }
  for (const button of editor.querySelectorAll("[data-equal]")) {
    const inputs = button.parentElement.querySelectorAll("[data-weight]");
    const sum = () => {
      let total = 0;
      for (const input of inputs) {
        const [n,d=1] = input.value.replace(",",".").split("/");
        total += Number(n) / Number(d);
      }
      button.previousElementSibling.textContent = "Сумма " + (Number.isFinite(total)
        ? total.toLocaleString("ru-RU", {maximumFractionDigits: 10}) : "—");
    };
    button.addEventListener("click", () => {
      for (const input of inputs) input.value = "1/" + inputs.length;
      sum();
      changed();
    });
    for (const input of inputs) input.addEventListener("input", sum);
    sum();
  }
}
const indexView = document.querySelector("#index");
if (indexView) {
  const metrics = document.querySelector("#metrics");
  const filters = document.querySelector("#filter-metrics");
  const intro = document.querySelector("#metric-intro");
  const originalIntro = intro?.textContent;
  function filterRows() {
    const {term, group, status} = filters.elements;
    const missing = location.hash === "#missing";
    const text = term.value.trim().toLocaleLowerCase("ru");
    let count = 0;
    for (const row of metrics.querySelectorAll(".metric-row")) {
      const admitted = row.querySelector("[data-admitted]").dataset.admitted;
      const name = row.querySelector(".metric-name").firstChild.textContent;
      row.hidden = (missing && admitted === "1") ||
        (group.value && row.parentElement.dataset.group !== group.value) ||
        (status.value && admitted !== status.value) ||
        !(row.dataset.metric + " " + name).toLocaleLowerCase("ru").includes(text);
      if (!row.hidden) count++;
    }
    document.querySelector("#metric-found").textContent = "Найдено " + count;
    document.querySelector("#metric-empty").hidden = count > 0 || (missing && !!document.querySelector("#no-gaps"));
  }
  filters.addEventListener("input", filterRows);
  // Read defaults only after the browser has finished its native reset.
  filters.addEventListener("reset", () => requestAnimationFrame(filterRows));
  filters.addEventListener("submit", event => event.preventDefault());
  function navigate() {
    const missing = location.hash === "#missing";
    const showTable = missing || location.hash === "#metrics" ||
      [...metrics.querySelectorAll("a[id]")].some(link => "#" + link.id === location.hash);
    indexView.hidden = Boolean(showTable);
    metrics.hidden = !showTable;
    metrics.querySelector("h1").textContent = missing ? "Недоступные метрики" : "Метрики";
    if (intro) intro.textContent = missing
      ? "Показатели вне оценки. Выберите строку, чтобы проверить причины пропуска."
      : originalIntro;
    filterRows();
    const gaps = metrics.querySelector(".gap-weights");
    if (gaps) gaps.hidden = !missing;
    const empty = document.querySelector("#no-gaps");
    if (empty) empty.hidden = !missing;
    for (const link of document.querySelectorAll("[data-nav], .switch a")) {
      const current = link.dataset.nav ? link.dataset.nav === (showTable ? "metrics" : "index")
        : link.hash === (missing ? "#missing" : "#metrics");
      if (current) link.setAttribute("aria-current","page");
      else link.removeAttribute("aria-current");
    }
    if (["#missing","#metrics","#index"].includes(location.hash)) window.scrollTo(0,0);
  }
  window.addEventListener("hashchange", navigate);
  navigate();
}
