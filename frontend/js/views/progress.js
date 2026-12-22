/**
 * Charts view: Single-user Target Curve vs Actuals (+ Working Wt / 1RM overlay),
 * alternate editable past-lifts Table view with PR/Peak highlighting, and Share Lift Card.
 */

import { renderBodyweightChart, renderTargetVsActualChart } from "../charts.js";
import { openBodyweightModal, openEditWorkoutModal } from "../modals.js";
import { openShareModal } from "../share.js";
import { companionArtHtml, escapeHtml, fmtDelta, fmtKg, state, statusBadge } from "../state.js";

function renderLiftTableHtml(selectedEx) {
  const rawPts = selectedEx?.actual_points || [];
  if (!rawPts.length) {
    return `<div class="card-subtle muted small">No logged sessions for ${escapeHtml(selectedEx?.name || "this lift")} yet.</div>`;
  }

  const ormVals = rawPts
    .map((p) => p.one_rm ?? p.estimated_1rm)
    .filter((v) => v !== null && v !== undefined && !Number.isNaN(Number(v)))
    .map(Number);
  const peakVal = ormVals.length ? Math.max(...ormVals) : null;

  const sorted = [...rawPts].sort((a, b) => {
    const dCmp = String(b.date || "").localeCompare(String(a.date || ""));
    if (dCmp !== 0) return dCmp;
    return Number(b.day || 0) - Number(a.day || 0);
  });

  const rowsHtml = sorted
    .map((p) => {
      const orm = p.one_rm ?? p.estimated_1rm;
      const isPeak = peakVal !== null && orm !== null && orm !== undefined && Math.abs(Number(orm) - peakVal) < 0.01;
      const isPr = Boolean(p.is_pr) || isPeak;
      const topSetStr = p.top_set
        ? `${fmtKg(p.top_set.weight)} × ${p.top_set.reps}${p.top_set.rpe != null ? ` @ ${p.top_set.rpe}` : ""}`
        : p.working_weight != null
        ? fmtKg(p.working_weight)
        : "—";
      const setsMeta = p.set_count > 1 ? ` <span class="dim small">(${p.set_count}s)</span>` : "";
      const ormStr =
        orm != null
          ? `<strong>${escapeHtml(fmtKg(orm))}</strong>${p.one_rm == null ? ` <span class="dim small">est</span>` : ""}`
          : "—";
      const badges = [
        isPeak ? `<span class="badge badge-peak">★ Peak</span>` : "",
        p.is_pr ? `<span class="badge badge-pr">🏆 PR</span>` : "",
      ]
        .filter(Boolean)
        .join(" ");

      return `
        <tr class="${isPr ? "log-row-pr" : ""}">
          <td class="num">
            <div><strong>${escapeHtml(p.date || "—")}</strong></div>
            <div class="dim small">Day ${escapeHtml(p.day ?? "—")}${badges ? ` ${badges}` : ""}</div>
          </td>
          <td class="num">${escapeHtml(topSetStr)}${setsMeta}</td>
          <td class="num">${ormStr}</td>
          <td>${p.status ? statusBadge(p.status, p.delta) : "—"}</td>
          <td class="log-notes-cell small muted">${p.notes ? escapeHtml(p.notes) : "—"}</td>
          <td style="text-align:right;">
            <button type="button" class="btn btn-secondary btn-sm" data-edit-log="${escapeHtml(p.log_id)}">Edit</button>
          </td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="row-between small muted" style="flex-wrap:wrap;gap:6px;">
      <span>${rawPts.length} session${rawPts.length === 1 ? "" : "s"}${peakVal !== null ? ` · Peak 1RM: <strong style="color:var(--mint);">${escapeHtml(fmtKg(peakVal))}</strong>` : ""}</span>
      <span><span class="badge badge-pr">🏆 PR</span> highlighted</span>
    </div>
    <div class="table-scroll">
      <table class="matrix-table lift-history-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Top Set</th>
            <th>1RM / e1RM</th>
            <th>Status</th>
            <th>Notes</th>
            <th style="text-align:right;">Action</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
  `;
}

function renderBodyweightTableHtml(bwChart) {
  const rawPts = bwChart?.actual_points || [];
  if (!rawPts.length) {
    return `<div class="card-subtle muted small">No bodyweight logs yet.</div>`;
  }
  const sorted = [...rawPts].sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));
  const rowsHtml = sorted
    .map((b) => {
      const targetStr = b.target != null ? `${fmtKg(b.target)} (${fmtDelta(b.delta)})` : "—";
      const statusHtml =
        b.target != null
          ? statusBadge(b.on_track ? "on_track" : "off_pace", b.delta)
          : `<span class="badge badge-logged">Logged</span>`;
      return `
        <tr>
          <td class="num">
            <div><strong>${escapeHtml(b.date || "—")}</strong></div>
            <div class="dim small">Day ${escapeHtml(b.day ?? "—")}</div>
          </td>
          <td class="num"><strong>${escapeHtml(fmtKg(b.weight))}</strong></td>
          <td class="num muted">${escapeHtml(targetStr)}</td>
          <td>${statusHtml}</td>
          <td class="log-notes-cell small muted">${b.notes ? escapeHtml(b.notes) : "—"}</td>
          <td style="text-align:right;">
            <button type="button" class="btn btn-secondary btn-sm" data-edit-bw-date="${escapeHtml(b.date)}">Edit</button>
          </td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="small muted">${rawPts.length} weigh-in${rawPts.length === 1 ? "" : "s"}</div>
    <div class="table-scroll">
      <table class="matrix-table lift-history-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Weight</th>
            <th>Target</th>
            <th>Status</th>
            <th>Notes</th>
            <th style="text-align:right;">Action</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
  `;
}

export function renderProgressView(containerEl, actions) {
  const charts = state.cache.charts;
  if (!state.activeBlockId || !charts) {
    containerEl.innerHTML = `<div class="card muted">Select or create a training block to view progress charts.</div>`;
    return;
  }

  const exercises = charts.exercises || [];
  const hasBw = Boolean(charts.bodyweight?.enabled);
  const tabs = [
    ...exercises.map((ex) => ({ slug: ex.slug, label: ex.name })),
    ...(hasBw ? [{ slug: "__bodyweight__", label: "Bodyweight" }] : []),
  ];

  if (!tabs.length) {
    containerEl.innerHTML = `
      <div class="card" style="display:flex;flex-direction:column;gap:10px;align-items:flex-start;">
        <h3 class="section-title" style="margin:0;">Strength &amp; Target Curves</h3>
        <div class="small muted">All lifts and bodyweight tracking are paused. Past logs are safe — turn tracking back on in Setup to see charts again.</div>
        <button type="button" class="btn btn-primary btn-sm" id="c-open-setup">Manage in Setup</button>
      </div>
    `;
    containerEl.querySelector("#c-open-setup").addEventListener("click", () => actions.switchTab("setup"));
    return;
  }

  if (!state.selectedChartSlug || !tabs.some((t) => t.slug === state.selectedChartSlug)) {
    state.selectedChartSlug = tabs[0]?.slug || null;
  }

  const isBw = state.selectedChartSlug === "__bodyweight__";
  const selectedEx = !isBw ? exercises.find((e) => e.slug === state.selectedChartSlug) : null;
  const isOneRmTarget = !isBw && selectedEx?.target_metric === "one_rm";
  const toggleLabel = isOneRmTarget ? "Show Working Wt (Top Set)" : "Show 1RM / Est. 1RM";
  const viewMode = state.chartViewMode === "table" ? "table" : "chart";

  containerEl.innerHTML = `
    <div class="card" style="display:flex;flex-direction:column;gap:12px;">
      <div class="row-between" style="flex-wrap:wrap;gap:8px;">
        <h3 class="section-title" style="margin:0;">Strength &amp; Target Curves</h3>
        <div class="row-inline" style="flex-wrap:wrap;gap:8px;">
          <div class="view-switch" role="group" aria-label="View mode">
            <button type="button" class="view-switch-btn ${viewMode === "chart" ? "active" : ""}" data-chart-mode="chart" aria-pressed="${viewMode === "chart"}">Chart</button>
            <button type="button" class="view-switch-btn ${viewMode === "table" ? "active" : ""}" data-chart-mode="table" aria-pressed="${viewMode === "table"}">Table</button>
          </div>
          ${
            !isBw && viewMode === "chart"
              ? `
                <label class="row-inline small muted" style="cursor:pointer;">
                  <input type="checkbox" id="toggle-1rm" ${state.showOneRmOverlay ? "checked" : ""} style="width:auto;" />
                  <span>${toggleLabel}</span>
                </label>
              `
              : ""
          }
          <button type="button" class="btn btn-mint btn-sm" id="c-share-card">Share Image</button>
        </div>
      </div>

      <div class="pill-scroll">
        ${tabs
          .map(
            (t) =>
              `<button type="button" class="pill-btn ${t.slug === state.selectedChartSlug ? "active" : ""}" data-chart-slug="${escapeHtml(t.slug)}" style="display:inline-flex;align-items:center;gap:6px;">${t.slug !== "__bodyweight__" ? companionArtHtml(t.slug, "xs") : ""}<span>${escapeHtml(t.label)}</span></button>`
          )
          .join("")}
      </div>

      ${
        !isBw && selectedEx
          ? `
            <div class="card-subtle row-inline" style="gap:12px;">
              ${companionArtHtml(selectedEx.slug || selectedEx.name, "md")}
              <div style="min-width:0;">
                <div style="font-weight:700;font-size:15px;">${escapeHtml(selectedEx.name)}</div>
                <div class="small muted">${
                  selectedEx.has_target
                    ? `1RM target curve: ${escapeHtml(String(selectedEx.start_weight))} kg → ${escapeHtml(String(selectedEx.goal_weight))} kg · ${
                        viewMode === "table" ? "Tap Edit to update any past lift" : "Tap any dot for top set &amp; reps"
                      }`
                    : viewMode === "table"
                    ? "Logged 1RM / e1RM &amp; working weights · Tap Edit to update"
                    : "Logged 1RM / e1RM &amp; working weights · Tap any dot for top set &amp; reps"
                }</div>
              </div>
            </div>
          `
          : ""
      }

      ${
        viewMode === "table"
          ? isBw
            ? renderBodyweightTableHtml(charts.bodyweight)
            : renderLiftTableHtml(selectedEx)
          : `
            <div id="chart-canvas"></div>
            <div class="row-inline small muted" style="flex-wrap:wrap;gap:14px;">
              ${
                isBw
                  ? `<span><span style="color:#9AA5B8;">---</span> Daily Bodyweight Target</span><span><span style="color:#34D399;">●</span> On track</span><span><span style="color:var(--coral);">●</span> Off pace</span>`
                  : isOneRmTarget
                  ? `<span><span style="color:#9AA5B8;">---</span> 1RM Target</span><span><span style="color:#34D399;">●</span> 1RM Hit / Beat</span><span><span style="color:var(--coral);">●</span> 1RM Missed</span>${state.showOneRmOverlay ? `<span><span style="color:#FBBF24;">—</span> Working Wt (Top Set)</span>` : ""}`
                  : `<span><span style="color:#9AA5B8;">---</span> Target Curve</span><span><span style="color:#34D399;">●</span> Hit / Beat</span><span><span style="color:var(--coral);">●</span> Missed</span>${state.showOneRmOverlay ? `<span><span style="color:#FBBF24;">—</span> 1RM / Est. 1RM</span>` : ""}`
              }
            </div>
          `
      }
    </div>
  `;

  if (viewMode === "chart") {
    const canvas = containerEl.querySelector("#chart-canvas");
    if (isBw) {
      renderBodyweightChart(canvas, charts.bodyweight, charts.duration_days, charts.current_day);
    } else {
      renderTargetVsActualChart(canvas, selectedEx, charts.duration_days, charts.current_day, state.showOneRmOverlay);
    }
  } else if (isBw) {
    for (const btn of containerEl.querySelectorAll("[data-edit-bw-date]")) {
      btn.addEventListener("click", () => {
        const dt = btn.getAttribute("data-edit-bw-date");
        const entry = (charts.bodyweight?.actual_points || []).find((b) => String(b.date) === String(dt));
        if (entry) {
          openBodyweightModal(actions.refreshActiveBlock, {
            log_date: entry.date,
            weight: entry.weight,
            notes: entry.notes || "",
          });
        }
      });
    }
  } else if (selectedEx) {
    for (const btn of containerEl.querySelectorAll("[data-edit-log]")) {
      btn.addEventListener("click", () => {
        const logId = btn.getAttribute("data-edit-log");
        const point = (selectedEx.actual_points || []).find((p) => String(p.log_id) === String(logId));
        if (point) {
          openEditWorkoutModal(selectedEx.block_exercise_id, point, actions.refreshActiveBlock);
        }
      });
    }
  }

  for (const btn of containerEl.querySelectorAll("[data-chart-mode]")) {
    btn.addEventListener("click", () => {
      state.chartViewMode = btn.getAttribute("data-chart-mode") === "table" ? "table" : "chart";
      actions.renderCurrentTab();
    });
  }

  containerEl.querySelector("#c-share-card").addEventListener("click", () => {
    openShareModal({
      mode: "summary",
      exerciseSlug: selectedEx?.slug || exercises[0]?.slug,
    });
  });

  for (const btn of containerEl.querySelectorAll("[data-chart-slug]")) {
    btn.addEventListener("click", () => {
      state.selectedChartSlug = btn.getAttribute("data-chart-slug");
      actions.renderCurrentTab();
    });
  }

  const ormToggle = containerEl.querySelector("#toggle-1rm");
  if (ormToggle) {
    ormToggle.addEventListener("change", () => {
      state.showOneRmOverlay = ormToggle.checked;
      actions.renderCurrentTab();
    });
  }
}
