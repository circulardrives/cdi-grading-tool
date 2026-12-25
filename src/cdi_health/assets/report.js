(function() {
  function setView(mode) {
    if (mode !== "simple" && mode !== "advanced") mode = "simple";
    document.body.setAttribute("data-view", mode);
    document.querySelectorAll(".mode-btn").forEach(function(b) {
      b.classList.toggle("active", b.getAttribute("data-view") === mode);
    });
    try { localStorage.setItem("cdi-report-view", mode); } catch (e) {}
  }

  document.querySelectorAll(".mode-btn").forEach(function(btn) {
    btn.addEventListener("click", function() {
      setView(btn.getAttribute("data-view"));
    });
  });

  try {
    var savedView = localStorage.getItem("cdi-report-view");
    if (savedView === "simple" || savedView === "advanced") setView(savedView);
  } catch (e) {}

  var tabs = document.querySelectorAll(".nav-tabs .tab-btn");
  var panels = document.querySelectorAll(".tab-panel");

  function show(slug) {
    tabs.forEach(function(t) {
      t.classList.toggle("active", t.getAttribute("data-tab") === slug);
    });
    panels.forEach(function(p) {
      p.classList.toggle("active", p.getAttribute("data-panel") === slug);
    });
    try { localStorage.setItem("cdi-report-tab", slug); } catch (e) {}
  }

  tabs.forEach(function(btn) {
    btn.addEventListener("click", function(e) {
      e.preventDefault();
      show(btn.getAttribute("data-tab"));
    });
  });

  var defaultTab = document.currentScript.dataset.defaultTab;
  var initial = defaultTab;
  try {
    var savedTab = localStorage.getItem("cdi-report-tab");
    if (savedTab) initial = savedTab;
  } catch (e) {}

  if (!Array.from(panels).some(function(panel) { return panel.dataset.panel === initial; })) {
    initial = defaultTab;
  }

  show(initial);

  (function cdiJsonModal() {
    var modal = document.getElementById("cdi-json-modal");
    if (!modal) return;
    var pre = modal.querySelector(".cdi-json-modal__pre");
    var titleEl = modal.querySelector(".cdi-json-modal__title");
    function openModal(jsonId, title) {
      var el = document.getElementById(jsonId);
      if (!el) return;
      try {
        var data = JSON.parse(el.textContent);
        pre.textContent = JSON.stringify(data, null, 2);
      } catch (err) {
        pre.textContent = el.textContent;
      }
      titleEl.textContent = title || "Log";
      modal.hidden = false;
      document.body.style.overflow = "hidden";
    }
    function closeModal() {
      modal.hidden = true;
      document.body.style.overflow = "";
    }
    document.addEventListener("click", function(e) {
      var btn = e.target.closest(".btn-json-log");
      if (btn) {
        e.preventDefault();
        openModal(btn.getAttribute("data-json-id"), btn.getAttribute("data-title"));
        return;
      }
      if (e.target.getAttribute("data-cdi-json-close")) closeModal();
    });
    document.addEventListener("keydown", function(e) {
      if (e.key === "Escape" && !modal.hidden) closeModal();
    });
  })();
})();
