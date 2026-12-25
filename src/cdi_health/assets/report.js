(() => {
  const query = document.querySelector("#query");
  const category = document.querySelector("#category");
  const reset = document.querySelector("#reset");
  const grades = document.querySelectorAll("[data-filter]");
  const modes = document.querySelectorAll("button[data-view]");
  const dialog = document.querySelector("#cdi-json-modal");
  const content = dialog.querySelector(".dialog-body");
  let grade = "";

  function show(title, node) {
    dialog.querySelector("h2").textContent = title;
    content.replaceChildren(node);
    dialog.showModal();
    content.scrollTop = 0;
  }

  // Rows, evidence and advanced metrics are rendered in the same order.
  // A serial can be missing or repeated, including across different benches.
  const groups = Array.from(document.querySelectorAll(".tab-panel"), panel => {
    const advanced = panel.querySelectorAll(".device-table--wide tbody tr");
    const cards = panel.querySelectorAll(".evidence-card");
    const rows = Array.from(panel.querySelectorAll("[data-grade]"), (row, index) => {
      row.querySelector(".evidence").addEventListener("click", () => {
        show("Drive evidence", cards[index].cloneNode(true));
      });
      const fields = Array.from(row.cells)
        .filter(cell => cell.matches(".col-serial, .host, .model"))
        .map(cell => cell.textContent.toLowerCase());
      return { row, metrics: advanced[index], fields };
    });
    return { panel, rows };
  });

  function filter() {
    const term = query.value.trim().toLowerCase();
    let total = 0;
    for (const { panel, rows } of groups) {
      const include = !category?.value || category.value === panel.dataset.panel;
      let visible = 0;
      for (const { row, metrics, fields } of rows) {
        const match = include && (!grade || row.dataset.grade === grade)
          && fields.some(field => field.includes(term));
        row.classList.toggle("filtered", !match);
        metrics.classList.toggle("filtered", !match);
        if (match) visible++;
      }
      panel.classList.toggle("filtered", !visible);
      total += visible;
    }
    grades.forEach(button => button.setAttribute("aria-pressed", button.dataset.filter === grade));
    document.querySelector("#result-count").textContent = total;
    document.querySelector("#empty").hidden = total > 0;
    reset.hidden = !(grade || term || category?.value);
  }

  query.addEventListener("input", filter);
  category?.addEventListener("change", filter);
  grades.forEach(button => button.addEventListener("click", () => {
    grade = grade === button.dataset.filter ? "" : button.dataset.filter;
    filter();
  }));
  reset.addEventListener("click", () => {
    query.value = grade = "";
    if (category) category.value = "";
    filter();
    query.focus();
  });
  modes.forEach(button => button.addEventListener("click", () => {
    document.body.dataset.view = button.dataset.view;
    modes.forEach(mode => mode.setAttribute("aria-pressed", mode === button));
  }));

  document.addEventListener("click", function cdiJsonModal(event) {
    const button = event.target.closest(".btn-json-log");
    if (!button) return;
    const data = document.getElementById(button.dataset.jsonId);
    if (!data) return;
    const pre = document.createElement("pre");
    try {
      pre.textContent = JSON.stringify(JSON.parse(data.textContent), null, 2);
    } catch {
      pre.textContent = data.textContent;
    }
    show(button.dataset.title || "Log", pre);
  });
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
  const theme = document.querySelector("#theme");
  function setDark(dark) {
    document.documentElement.classList.toggle("dark", dark);
    theme.setAttribute("aria-pressed", dark);
  }
  setDark(window.matchMedia("(prefers-color-scheme: dark)").matches);
  theme.addEventListener("click", () => setDark(theme.getAttribute("aria-pressed") !== "true"));
  document.querySelector("#print").addEventListener("click", () => window.print());
  filter();
  document.body.classList.add("interactive-ready");
})();
