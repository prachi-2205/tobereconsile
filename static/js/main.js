/* ───────────────────────────────────────────────────────────────────────────
   GST Reconciliation – Frontend JavaScript
   ─────────────────────────────────────────────────────────────────────────── */

// ── Sidebar toggle ─────────────────────────────────────────────────────────

document.addEventListener("DOMContentLoaded", function () {
  const toggleBtn = document.getElementById("sidebarToggle");
  const sidebar   = document.getElementById("sidebar");

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", function () {
      sidebar.classList.toggle("collapsed");
      try { localStorage.setItem("sidebarCollapsed", sidebar.classList.contains("collapsed")); }
      catch (e) {}
    });

    // Restore saved state
    try {
      if (localStorage.getItem("sidebarCollapsed") === "true") {
        sidebar.classList.add("collapsed");
      }
    } catch (e) {}
  }

  // Auto-dismiss flash alerts after 6 s
  setTimeout(function () {
    document.querySelectorAll(".alert.alert-dismissible").forEach(function (el) {
      const bsAlert = bootstrap.Alert.getOrCreateInstance(el);
      bsAlert.close();
    });
  }, 6000);

  // GSTIN upper-case inputs
  document.querySelectorAll("input.text-uppercase").forEach(function (inp) {
    inp.addEventListener("input", function () {
      const pos = this.selectionStart;
      this.value = this.value.toUpperCase();
      this.setSelectionRange(pos, pos);
    });
  });
});


// ── Task polling helper ────────────────────────────────────────────────────
// Used by data.html and reconciliation.html to poll background tasks.

/**
 * Poll /api/task-status/<taskId> every 2 s until status is 'done' or 'error'.
 * Calls onUpdate(task) with each response.
 */
function pollTask(taskId, onUpdate, intervalMs) {
  if (!taskId) return;
  intervalMs = intervalMs || 2000;

  const handle = setInterval(function () {
    fetch("/api/task-status/" + encodeURIComponent(taskId))
      .then(function (r) { return r.json(); })
      .then(function (task) {
        onUpdate(task);
        if (task.status === "done" || task.status === "error" || task.status === "unknown") {
          clearInterval(handle);
        }
      })
      .catch(function (err) {
        console.warn("pollTask error:", err);
        clearInterval(handle);
      });
  }, intervalMs);
}


// ── Number formatting ──────────────────────────────────────────────────────

function formatINR(value) {
  if (value == null || value === "") return "—";
  return new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}


// ── Confirm-delete helper ─────────────────────────────────────────────────

document.querySelectorAll("[data-confirm]").forEach(function (el) {
  el.addEventListener("click", function (e) {
    if (!confirm(this.dataset.confirm)) {
      e.preventDefault();
    }
  });
});


// ── Toast notification helper ─────────────────────────────────────────────

function showToast(message, type) {
  type = type || "info";
  const toastContainer = document.getElementById("toastContainer") ||
    (function () {
      const c = document.createElement("div");
      c.id = "toastContainer";
      c.style.cssText = "position:fixed;bottom:1rem;right:1rem;z-index:9999;";
      document.body.appendChild(c);
      return c;
    })();

  const id   = "toast_" + Date.now();
  const html = `
    <div id="${id}" class="toast align-items-center text-bg-${type} border-0 show mb-2" role="alert">
      <div class="d-flex">
        <div class="toast-body">${message}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto"
                data-bs-dismiss="toast"></button>
      </div>
    </div>`;
  toastContainer.insertAdjacentHTML("beforeend", html);

  const el = document.getElementById(id);
  setTimeout(function () {
    const bsToast = bootstrap.Toast.getOrCreateInstance(el);
    bsToast.hide();
    setTimeout(function () { el.remove(); }, 600);
  }, 4000);
}
