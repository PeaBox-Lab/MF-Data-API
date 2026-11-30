(() => {
  "use strict";

  const cfg = Object.assign(
    { mode: "server", apiBase: "/api/v1" },
    window.MFDATA_CONFIG || {}
  );
  const BASE = String(cfg.apiBase || "/api/v1").replace(/\/+$/, "");
  const STATIC =
    cfg.mode === "static" ||
    location.protocol === "file:" ||
    !BASE.startsWith("/");
  const PAGE_SIZE = 100;

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const inr = new Intl.NumberFormat("en-IN");

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function crore(value) {
    return value === null || value === undefined
      ? "Not available"
      : `₹${inr.format(value)} cr`;
  }

  function pct(value) {
    return value === null || value === undefined ? "—" : `${Number(value).toFixed(2)}%`;
  }

  function holdingPreview(fund) {
    const rows = Array.isArray(fund.topHoldings) ? fund.topHoldings : [];
    if (!rows.length) {
      return '<p class="muted text-sm fund-holdings-empty">Top holdings: Pending source</p>';
    }
    const count = fund.holdingsCount || rows.length;
    const scope = fund.holdingsTotal ? `Top ${count} of ${fund.holdingsTotal}` : `Top ${count}`;
    const asOf = fund.holdingsAsOf ? ` · ${fund.holdingsAsOf}` : "";
    const lines = rows
      .slice(0, 3)
      .map(
        (item) =>
          `<div class="holding-line"><span>${escapeHtml(item.name)}</span>` +
          `<strong>${escapeHtml(pct(item.weightPercent))}</strong></div>`
      )
      .join("");
    return (
      '<div class="fund-holdings">' +
      `<div class="fund-holdings-head"><small>Top holdings</small><span>${escapeHtml(scope + asOf)}</span></div>` +
      lines +
      "</div>"
    );
  }

  function detailsPreview(fund) {
    const parts = [];
    if (fund.expenseRatio !== null && fund.expenseRatio !== undefined) {
      parts.push(`<span>TER <strong>${escapeHtml(pct(fund.expenseRatio))}</strong></span>`);
    }
    const periods = fund.riskMetrics || {};
    const period = ["3Y", "1Y", "5Y", "10Y"].find((key) => periods[key]);
    const risk = period ? periods[period] : null;
    if (risk && risk.trailingCagr !== undefined && risk.trailingCagr !== null) {
      parts.push(
        `<span>${period} CAGR <strong>${escapeHtml(pct(risk.trailingCagr))}</strong></span>`
      );
    }
    if (risk && risk.sharpeRatio !== undefined && risk.sharpeRatio !== null) {
      parts.push(
        `<span>${period} Sharpe <strong>${escapeHtml(Number(risk.sharpeRatio).toFixed(2))}</strong></span>`
      );
    }
    const peer = ((fund.peerGroup || {}).periods || {})[period];
    if (peer && peer.trailingCagr !== undefined && peer.trailingCagr !== null) {
      parts.push(
        `<span>Peer median <strong>${escapeHtml(pct(peer.trailingCagr))}</strong></span>`
      );
    }
    return parts.length
      ? `<div class="fund-details-preview">${parts.join("")}</div>`
      : "";
  }

  function apiUrl(path) {
    return new URL(BASE + path, document.baseURI);
  }

  async function loadPayload(name) {
    const urls = [apiUrl(`/holdings/${name}.json`)];
    if (!STATIC) {
      urls.push(new URL(`api/v1/holdings/${name}.json`, document.baseURI));
    }
    let lastError = null;
    for (const url of urls) {
      try {
        const response = await fetch(url, { headers: { Accept: "application/json" } });
        if (response.ok) return await response.json();
        lastError = new Error(`HTTP ${response.status}`);
      } catch (error) {
        lastError = error;
      }
    }
    throw lastError || new Error("Holdings data unavailable");
  }

  function setupOverview(payload) {
    const summary = payload.summary || [];
    $$("[data-group-stat]").forEach((el) => {
      const group = el.getAttribute("data-group-stat");
      const field = el.getAttribute("data-field");
      const row = summary.find((item) => item.group === group);
      if (row && row[field] !== undefined) {
        el.textContent =
          field === "totalAumCrore" ? `₹${inr.format(row[field] || 0)} cr` : inr.format(row[field]);
      }
    });
  }

  function fundCard(fund) {
    const flags = [];
    if (fund.priority) flags.push('<span class="pill">Priority</span>');
    flags.push(`<span class="pill">${escapeHtml(fund.group)}</span>`);
    if (!fund.isOpenEnded) flags.push('<span class="pill">Close-ended</span>');
    const nav = fund.latestNav ? `₹${escapeHtml(fund.latestNav)}` : "—";
    return `
      <a class="card fund-card" href="${escapeHtml(fund.pageUrl)}">
        <div class="fund-card-flags">${flags.join("")}</div>
        <h3>${escapeHtml(fund.schemeName)}</h3>
        <p class="muted text-sm">${escapeHtml(fund.fundHouse)} · #${escapeHtml(fund.schemeCode)}</p>
        <div class="fund-card-kpis">
          <span><small>Latest NAV</small><strong>${nav}</strong></span>
          <span><small>Avg AUM (quarter)</small><strong>${escapeHtml(crore(fund.avgAumCrore))}</strong></span>
          <span><small>1-month NAV</small><strong>${escapeHtml(pct(fund.navChange1m))}</strong></span>
        </div>
        ${holdingPreview(fund)}
        ${detailsPreview(fund)}
        <p class="muted text-sm">${escapeHtml(fund.schemeCategory)}</p>
      </a>`;
  }

  function setupList(payload) {
    const group = document.body.getAttribute("data-holdings-group") || "";
    const input = $("#holdings-search");
    const priorityOnly = $("#holdings-priority");
    const list = $("#fund-list");
    const pagination = $("#fund-pagination");
    const count = $("#fund-count");
    if (!list) return;

    const funds = (payload.funds || [])
      .filter((fund) => !group || fund.group === group)
      .sort((a, b) => {
        if (a.priority !== b.priority) return a.priority ? -1 : 1;
        const aum = (b.avgAumCrore || 0) - (a.avgAumCrore || 0);
        if (aum) return aum;
        return String(a.schemeName).localeCompare(String(b.schemeName));
      });

    let page = 1;
    function render() {
      const needle = (input?.value || "").trim().toLowerCase();
      const filtered = funds.filter((fund) => {
        if (priorityOnly?.checked && !fund.priority) return false;
        if (!needle) return true;
        return (
          String(fund.schemeName).toLowerCase().includes(needle) ||
          String(fund.fundHouse).toLowerCase().includes(needle) ||
          String(fund.schemeCode).includes(needle)
        );
      });
      const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
      page = Math.min(page, pages);
      const start = (page - 1) * PAGE_SIZE;
      const visible = filtered.slice(start, start + PAGE_SIZE);

      if (count) {
        count.textContent = `${inr.format(filtered.length)} fund${filtered.length === 1 ? "" : "s"}`;
      }
      list.innerHTML = visible.length
        ? visible.map(fundCard).join("")
        : '<p class="muted">No funds match these filters.</p>';

      if (pagination) {
        pagination.innerHTML = "";
        const add = (label, target, disabled = false) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "btn btn-ghost btn-sm";
          button.textContent = label;
          button.disabled = disabled;
          button.addEventListener("click", () => {
            page = target;
            render();
            list.scrollIntoView({ behavior: "smooth", block: "start" });
          });
          pagination.appendChild(button);
        };
        add("← Previous", page - 1, page <= 1);
        const label = document.createElement("span");
        label.className = "text-sm muted";
        label.textContent = `Page ${page} of ${pages}`;
        pagination.appendChild(label);
        add("Next →", page + 1, page >= pages);
      }
    }

    input?.addEventListener("input", () => {
      page = 1;
      render();
    });
    priorityOnly?.addEventListener("change", () => {
      page = 1;
      render();
    });
    render();
  }

  document.addEventListener("DOMContentLoaded", async () => {
    const root = $("#holdings-data-status");
    try {
      const payload = await loadPayload("funds");
      setupOverview(payload);
      setupList(payload);
      if (root) root.textContent = "";
    } catch (error) {
      if (root) {
        root.textContent =
          "Holdings data could not be loaded. The static JSON export runs after each NAV update.";
      }
    }
  });
})();
