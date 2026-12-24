/**
 * Modal dialogs: Hybrid Workout Logger, Bodyweight Logger, and Create Training Block.
 */

import { api } from "./api.js";
import {
  REACTION_EMOJIS,
  avatarHtml,
  companionArtHtml,
  escapeHtml,
  fmtKg,
  fmtRelativeTime,
  fmtShortDate,
  mroundClient,
  showToast,
  state,
  todayIso,
} from "./state.js";
import { computeSetsSummary, countValidSets, pickTopSet, suggestedWorkingWeight } from "./plansEngine.js";

const LOG_DRAFTS_KEY = "pairlift_log_drafts_v1";

let activeModalOnClose = null;
let activeEscHandler = null;

function draftKey(blockId, exId) {
  return `${String(blockId)}::${String(exId)}`;
}

function loadAllDrafts() {
  try {
    if (typeof localStorage === "undefined") return {};
    const raw = localStorage.getItem(LOG_DRAFTS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function saveAllDrafts(map) {
  try {
    if (typeof localStorage === "undefined") return;
    if (!Object.keys(map).length) {
      localStorage.removeItem(LOG_DRAFTS_KEY);
    } else {
      localStorage.setItem(LOG_DRAFTS_KEY, JSON.stringify(map));
    }
  } catch {
    // ignore storage quota errors
  }
}

function emitDraftChanged() {
  try {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("pairlift:draft-changed"));
    }
  } catch {
    // ignore in non-browser environments
  }
}

export function getLogDraft(blockId, exId) {
  if (!blockId || !exId) return null;
  const all = loadAllDrafts();
  return all[draftKey(blockId, exId)] || null;
}

export function saveLogDraft(blockId, exId, draftObj) {
  if (!blockId || !exId || !draftObj) return null;
  const all = loadAllDrafts();
  const entry = {
    ...draftObj,
    block_id: String(blockId),
    block_exercise_id: String(exId),
    updated_at: new Date().toISOString(),
  };
  all[draftKey(blockId, exId)] = entry;
  saveAllDrafts(all);
  emitDraftChanged();
  return entry;
}

export function clearLogDraft(blockId, exId) {
  if (!blockId || !exId) return;
  const all = loadAllDrafts();
  const k = draftKey(blockId, exId);
  if (k in all) {
    delete all[k];
    saveAllDrafts(all);
    emitDraftChanged();
  }
}

export function listBlockLogDrafts(blockId) {
  if (!blockId) return [];
  const prefix = `${String(blockId)}::`;
  const all = loadAllDrafts();
  return Object.entries(all)
    .filter(([k, v]) => k.startsWith(prefix) && v && typeof v === "object")
    .map(([, v]) => v)
    .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
}

export function clearAllLogDrafts() {
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.removeItem(LOG_DRAFTS_KEY);
    }
    emitDraftChanged();
  } catch {
    // ignore
  }
}

function cleanupModalListeners() {
  if (activeEscHandler && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
    document.removeEventListener("keydown", activeEscHandler);
  }
  activeEscHandler = null;
}

export function closeModal({ skipOnClose = false } = {}) {
  const onClose = skipOnClose ? null : activeModalOnClose;
  activeModalOnClose = null;
  cleanupModalListeners();
  const root = document.getElementById("modal-root");
  if (root) root.innerHTML = "";
  if (typeof onClose === "function") onClose();
}

export function mountModal(innerHtml, onMount, { onClose = null } = {}) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  activeModalOnClose = null;
  cleanupModalListeners();
  root.innerHTML = `
    <div class="modal-backdrop" id="modal-backdrop">
      <div class="modal-sheet" role="dialog" aria-modal="true">
        ${innerHtml}
      </div>
    </div>
  `;
  activeModalOnClose = typeof onClose === "function" ? onClose : null;
  const backdrop = document.getElementById("modal-backdrop");
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) closeModal();
  });
  const closeBtn = root.querySelector("[data-close-modal]");
  if (closeBtn) closeBtn.addEventListener("click", () => closeModal());
  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    activeEscHandler = (e) => {
      if (e.key === "Escape") closeModal();
    };
    document.addEventListener("keydown", activeEscHandler);
  }
  if (onMount) onMount(root);
}

function computeClientDayTarget(card, dateStr) {
  const dash = state.cache.dashboard;
  if (!dash || !card || !card.has_target || !card.today_target) return null;
  if (dateStr === dash.time.today_date) return card.today_target.target;
  const start = new Date(dash.block.start_date + "T00:00:00");
  const cur = new Date(dateStr + "T00:00:00");
  const dur = Math.max(1, dash.block.duration_days);
  const day = Math.max(1, Math.min(dur, Math.round((cur - start) / 86400000) + 1));
  if (card.plan_type === "linear" && card.start_weight != null && card.goal_weight != null) {
    const raw = card.start_weight + (card.goal_weight - card.start_weight) * ((day - 1) / Math.max(dur - 1, 1));
    return mroundClient(raw, card.increment || 2.5);
  }
  return card.today_target.target;
}

export function openEditWorkoutModal(exId, logEntry, onSaved = null) {
  return openLogWorkoutModal(exId, onSaved, { editLog: logEntry });
}

export function openLogWorkoutModal(preselectedExerciseId = null, onSaved = null, optionsOrPreset = null) {
  const dash = state.cache.dashboard;
  const block = state.activeBlockDetail?.block || dash?.block;
  const cards = dash?.today_cards || [];
  const allExercises = state.activeBlockDetail?.exercises || cards.map((c) => ({
    id: c.block_exercise_id,
    name: c.name,
    default_increment: c.default_increment || 2.5,
  }));
  const trackedExercises = allExercises.filter((e) => e.is_tracked !== false);

  if (!block || !allExercises.length) {
    showToast("Create or select a training block first.", true);
    return;
  }

  const isOptsObj =
    optionsOrPreset &&
    typeof optionsOrPreset === "object" &&
    ("preset" in optionsOrPreset || "editLog" in optionsOrPreset);
  const editLog = isOptsObj ? optionsOrPreset.editLog || null : null;
  const preset = isOptsObj ? optionsOrPreset.preset || null : optionsOrPreset;
  const isEditMode = Boolean(editLog);
  const exercises = isEditMode ? allExercises : trackedExercises;

  if (!isEditMode && !exercises.length) {
    showToast("All lifts are paused — enable tracking in Setup.", true);
    return;
  }

  const trackedIdSet = new Set(exercises.map((e) => String(e.id)));
  let initialExId = preselectedExerciseId || exercises[0].id;
  if (!isEditMode && !preselectedExerciseId) {
    const drafts = listBlockLogDrafts(block.id);
    const recentDraft = drafts.find((d) => trackedIdSet.has(String(d.block_exercise_id)));
    if (recentDraft) initialExId = recentDraft.block_exercise_id;
  }

  const hasPreset = !isEditMode && Boolean(preset && Number(preset.weight) > 0 && Number(preset.reps) > 0);
  const editSetsRaw = isEditMode && Array.isArray(editLog.sets) ? editLog.sets : [];
  let setsExpanded = isEditMode ? editSetsRaw.length > 0 : true;
  let setRows = isEditMode
    ? editSetsRaw.length > 0
      ? editSetsRaw.map((s) => ({
          weight: s.weight != null ? String(s.weight) : "",
          reps: s.reps != null ? String(s.reps) : "5",
          rpe: s.rpe != null ? String(s.rpe) : "",
        }))
      : [{ weight: "", reps: 5, rpe: "" }]
    : hasPreset
    ? [{ weight: String(preset.weight), reps: Number(preset.reps), rpe: "" }]
    : [{ weight: "", reps: 5, rpe: "" }];

  const getCard = (exId) => cards.find((c) => String(c.block_exercise_id) === String(exId));
  let currentExId = String(initialExId);
  let draftRestoredOnOpen = false;
  let suppressDraftClose = false;
  let persistDraftFn = null;

  const initDate = isEditMode ? String(editLog.date || editLog.log_date || todayIso()).slice(0, 10) : todayIso();
  const initNotes = isEditMode ? String(editLog.notes || "") : "";
  const initOneRm = isEditMode && editLog.one_rm != null ? String(editLog.one_rm) : "";

  mountModal(
    `
      <div class="row-between">
        <h3 style="margin:0;font-size:18px;">${isEditMode ? "Edit Workout" : "Log Workout"}</h3>
        <button class="btn-ghost btn-sm" data-close-modal aria-label="Close">✕</button>
      </div>

      ${
        isEditMode
          ? ""
          : `<div id="lw-draft-banner" class="draft-banner" hidden>
              <span class="small">Draft restored</span>
              <button type="button" class="btn btn-ghost btn-sm" id="lw-discard-draft">Discard</button>
            </div>`
      }

      <form id="log-workout-form" style="display:flex;flex-direction:column;gap:12px;">
        <div class="grid-2">
          <div class="form-field">
            <label for="lw-ex">Exercise</label>
            <select id="lw-ex" ${isEditMode ? "disabled" : ""}>
              ${exercises
                .map(
                  (ex) =>
                    `<option value="${escapeHtml(ex.id)}" ${String(ex.id) === String(initialExId) ? "selected" : ""}>${escapeHtml(ex.name)}</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="form-field">
            <label for="lw-date">Date</label>
            <input id="lw-date" type="date" value="${escapeHtml(initDate)}" required />
          </div>
        </div>

        <div id="lw-target-banner" class="card-subtle small"></div>

        <div class="grid-2">
          <div class="form-field">
            <label for="lw-weight">Top Set / Working Wt (kg)</label>
            <input id="lw-weight" type="number" step="0.25" min="0" placeholder="e.g. 60" />
            <div class="row-inline" id="lw-quick-btns" style="margin-top:4px;flex-wrap:wrap;"></div>
          </div>
          <div class="form-field">
            <label for="lw-1rm">Actual 1RM (kg, optional)</label>
            <input id="lw-1rm" type="number" step="0.25" min="0" placeholder="Optional" value="${escapeHtml(initOneRm)}" />
          </div>
        </div>

        <div>
          <button type="button" id="lw-toggle-sets" class="btn btn-secondary btn-sm">
            ${setsExpanded ? "− Hide Sets × Reps × RPE" : "+ Expand Sets × Reps × RPE (auto e1RM)"}
          </button>
        </div>

        <div id="lw-sets-panel" ${setsExpanded ? "" : "hidden"} class="card-subtle" style="display:${setsExpanded ? "flex" : "none"};flex-direction:column;gap:8px;">
          <div class="row-between">
            <span class="small muted">Sets × Reps × RPE</span>
            <button type="button" id="lw-add-set" class="btn btn-mint btn-sm">+ Add Set</button>
          </div>
          <div class="set-row-head" aria-hidden="true">
            <span>Weight (kg)</span><span>Reps</span><span>RPE</span><span></span>
          </div>
          <div id="lw-sets-rows" style="display:flex;flex-direction:column;gap:6px;"></div>
          <div id="lw-sets-summary" class="small muted"></div>
        </div>

        <div id="lw-eval-preview" class="small"></div>

        <div class="form-field">
          <label for="lw-notes">Notes (optional)</label>
          <input id="lw-notes" type="text" placeholder="How did it feel? Bar speed, cues..." maxlength="300" value="${escapeHtml(initNotes)}" />
        </div>

        <button type="submit" class="btn btn-primary btn-block" id="lw-submit">${isEditMode ? "Save Changes" : "Save Workout"}</button>
        ${
          isEditMode
            ? `<button type="button" class="btn btn-ghost btn-sm" id="lw-delete-entry" style="align-self:center;color:var(--crimson);">Delete Entry</button>`
            : ""
        }
      </form>
      ${
        !isEditMode && (dash?.recent_logs?.length || 0) > 0
          ? `<button type="button" class="btn btn-ghost btn-sm" id="lw-manage-logs" style="align-self:center;color:var(--text-muted);">Manage past logs…</button>`
          : ""
      }
    `,
    (root) => {
      const exSel = root.querySelector("#lw-ex");
      const dateIn = root.querySelector("#lw-date");
      const wwIn = root.querySelector("#lw-weight");
      const oneRmIn = root.querySelector("#lw-1rm");
      const notesIn = root.querySelector("#lw-notes");
      const draftBanner = root.querySelector("#lw-draft-banner");
      const discardBtn = root.querySelector("#lw-discard-draft");
      const banner = root.querySelector("#lw-target-banner");
      const quickBtns = root.querySelector("#lw-quick-btns");
      const toggleSetsBtn = root.querySelector("#lw-toggle-sets");
      const setsPanel = root.querySelector("#lw-sets-panel");
      const setsRowsEl = root.querySelector("#lw-sets-rows");
      const setsSummaryEl = root.querySelector("#lw-sets-summary");
      const addSetBtn = root.querySelector("#lw-add-set");
      const evalEl = root.querySelector("#lw-eval-preview");
      let manualWorkingWeight = false;

      const hasMeaningfulDraft = () => {
        if (wwIn.value !== "" || oneRmIn.value !== "" || notesIn.value.trim() !== "") return true;
        if (setRows.length > 1) return true;
        return setRows.some((r) => String(r.weight ?? "") !== "" || String(r.rpe ?? "") !== "");
      };

      const syncSetsPanelVisibility = () => {
        setsPanel.hidden = !setsExpanded;
        setsPanel.style.display = setsExpanded ? "flex" : "none";
        toggleSetsBtn.textContent = setsExpanded
          ? "− Hide Sets × Reps × RPE"
          : "+ Expand Sets × Reps × RPE (auto e1RM)";
      };

      const persistDraft = (exId = currentExId) => {
        if (isEditMode || suppressDraftClose) return false;
        if (hasMeaningfulDraft()) {
          saveLogDraft(block.id, exId, {
            log_date: dateIn.value || todayIso(),
            working_weight: wwIn.value,
            one_rm: oneRmIn.value,
            notes: notesIn.value,
            setsExpanded,
            sets: setRows.map((r) => ({ weight: r.weight, reps: r.reps, rpe: r.rpe })),
          });
          return true;
        }
        clearLogDraft(block.id, exId);
        return false;
      };
      persistDraftFn = persistDraft;

      const setDraftBannerVisible = (visible) => {
        if (draftBanner) draftBanner.hidden = !visible;
      };

      const applyDraft = (draft) => {
        dateIn.value = draft.log_date || todayIso();
        wwIn.value = draft.working_weight != null ? String(draft.working_weight) : "";
        oneRmIn.value = draft.one_rm != null ? String(draft.one_rm) : "";
        notesIn.value = draft.notes != null ? String(draft.notes) : "";
        setsExpanded = draft.setsExpanded !== false;
        setRows =
          Array.isArray(draft.sets) && draft.sets.length
            ? draft.sets.map((r) => ({
                weight: r.weight != null ? String(r.weight) : "",
                reps: r.reps != null ? String(r.reps) : "5",
                rpe: r.rpe != null ? String(r.rpe) : "",
              }))
            : [{ weight: "", reps: 5, rpe: "" }];
        manualWorkingWeight = wwIn.value !== "";
        syncSetsPanelVisibility();
        setDraftBannerVisible(true);
      };

      const resetToCleanForm = () => {
        dateIn.value = todayIso();
        wwIn.value = "";
        oneRmIn.value = "";
        notesIn.value = "";
        setsExpanded = true;
        setRows = [{ weight: "", reps: 5, rpe: "" }];
        manualWorkingWeight = false;
        syncSetsPanelVisibility();
        setDraftBannerVisible(false);
      };

      const refreshPreview = () => {
        const exId = exSel.value;
        const card = getCard(exId);
        const inc = card?.increment || 2.5;
        const tVal = computeClientDayTarget(card, dateIn.value || todayIso());

        const selectedExObj = exercises.find((e) => String(e.id) === String(exId));
        const art = companionArtHtml(card?.slug || card?.name || selectedExObj?.name || "", "md");
        const s5 = tVal != null ? suggestedWorkingWeight(tVal, 5, inc) : null;
        const s3 = tVal != null ? suggestedWorkingWeight(tVal, 3, inc) : null;
        wwIn.placeholder = s5 != null ? `e.g. ${s5}` : "e.g. 60";

        if (card && card.has_target && card.today_target) {
          banner.innerHTML = `
            <div class="row-between" style="gap:10px;">
              <div class="row-inline" style="gap:10px;min-width:0;">
                ${art}
                <div style="min-width:0;">
                  <div><strong>${escapeHtml(card.name)}</strong> 1RM target: <strong style="color:var(--mint)">${escapeHtml(fmtKg(tVal))}</strong></div>
                  <div class="muted">${
                    s5 != null && s3 != null
                      ? `Suggested working: <strong>5× ${escapeHtml(fmtKg(s5))}</strong> · <strong>3× ${escapeHtml(fmtKg(s3))}</strong>`
                      : escapeHtml(card.today_target.prescription)
                  }</div>
                </div>
              </div>
            </div>
          `;
          quickBtns.innerHTML = `
            ${s5 != null ? `<button type="button" class="btn btn-mint btn-sm" data-preset-reps="5" data-preset-w="${s5}">5× @ ${fmtKg(s5, "")}</button>` : ""}
            ${s3 != null ? `<button type="button" class="btn btn-secondary btn-sm" data-preset-reps="3" data-preset-w="${s3}">3× @ ${fmtKg(s3, "")}</button>` : ""}
            <button type="button" class="btn btn-secondary btn-sm" data-preset-1rm="${tVal}">1RM ${fmtKg(tVal, "")}</button>
          `;
          for (const b of quickBtns.querySelectorAll("[data-preset-w]")) {
            b.addEventListener("click", () => {
              const w = Number(b.getAttribute("data-preset-w"));
              const r = Number(b.getAttribute("data-preset-reps"));
              setsExpanded = true;
              setsPanel.hidden = false;
              setsPanel.style.display = "flex";
              toggleSetsBtn.textContent = "− Hide Sets × Reps × RPE";
              setRows[0] = { weight: String(w), reps: r, rpe: setRows[0]?.rpe || "" };
              oneRmIn.value = "";
              manualWorkingWeight = false;
              wwIn.value = String(w);
              renderSets();
              refreshPreview();
              persistDraft();
            });
          }
          const btn1rm = quickBtns.querySelector("[data-preset-1rm]");
          if (btn1rm) {
            btn1rm.addEventListener("click", () => {
              oneRmIn.value = btn1rm.getAttribute("data-preset-1rm");
              refreshPreview();
              persistDraft();
            });
          }
        } else {
          banner.innerHTML = `
            <div class="row-inline" style="gap:10px;">
              ${art}
              <span class="muted">No target configured for ${escapeHtml(card?.name || selectedExObj?.name || "this lift")} yet (still logs normally!).</span>
            </div>
          `;
          quickBtns.innerHTML = "";
        }

        let topSetW = null;
        let bestEst = null;
        if (setsExpanded) {
          const sum = computeSetsSummary(setRows);
          topSetW = sum.topWeight;
          bestEst = sum.best1rm;
          if (topSetW !== null && !manualWorkingWeight) {
            wwIn.value = String(topSetW);
          }
          const ts = sum.topSet;
          setsSummaryEl.innerHTML = ts
            ? `Top set: <strong>${escapeHtml(fmtKg(ts.weight))} × ${escapeHtml(ts.reps)}${ts.rpe !== null ? ` @ RPE ${escapeHtml(ts.rpe)}` : ""}</strong> · e1RM: <strong style="color:var(--amber)">${escapeHtml(fmtKg(bestEst))}</strong> · Vol: <strong>${escapeHtml(fmtKg(Math.round(sum.totalVolume)))}</strong>`
            : `Enter weight, reps &amp; RPE to auto-calculate e1RM and volume.`;
        }

        const wwVal = wwIn.value !== "" ? Number(wwIn.value) : topSetW;
        const ormVal = oneRmIn.value !== "" ? Number(oneRmIn.value) : bestEst;
        const isOneRmMetric = (card?.target_metric || "one_rm") === "one_rm";
        const metricVal = isOneRmMetric ? ormVal : (wwVal ?? ormVal);

        if (tVal != null && metricVal != null && !Number.isNaN(metricVal)) {
          const delta = Math.round((metricVal - tVal) * 100) / 100;
          const targetNoun = isOneRmMetric ? "1RM target" : "target";
          if (delta > 0) {
            evalEl.innerHTML = `<span class="badge badge-beat">🔥 Beats ${targetNoun} by +${fmtKg(delta)}</span>`;
          } else if (delta === 0) {
            evalEl.innerHTML = `<span class="badge badge-hit">✅ Right on ${targetNoun}</span>`;
          } else {
            evalEl.innerHTML = `<span class="badge badge-missed">⚡ ${fmtKg(delta)} vs ${targetNoun}</span>`;
          }
        } else if (isOneRmMetric && tVal != null && wwVal != null && !Number.isNaN(wwVal)) {
          evalEl.innerHTML = `<span class="dim">Add sets × reps (or 1RM) to score vs ${escapeHtml(fmtKg(tVal))} 1RM target</span>`;
        } else {
          evalEl.innerHTML = "";
        }
      };

      const renderSets = () => {
        setsRowsEl.innerHTML = setRows
          .map(
            (r, idx) => `
            <div class="set-row" data-set-idx="${idx}">
              <input type="number" step="0.25" min="0" placeholder="kg" value="${escapeHtml(r.weight)}" data-field="weight" />
              <input type="number" step="1" min="1" placeholder="reps" value="${escapeHtml(r.reps)}" data-field="reps" />
              <input type="number" step="0.5" min="1" max="10" placeholder="RPE" value="${escapeHtml(r.rpe)}" data-field="rpe" />
              <button type="button" class="btn-ghost btn-sm" data-rm-set="${idx}" aria-label="Remove set">✕</button>
            </div>
          `
          )
          .join("");
        for (const rowEl of setsRowsEl.querySelectorAll(".set-row")) {
          const idx = Number(rowEl.getAttribute("data-set-idx"));
          for (const inp of rowEl.querySelectorAll("input")) {
            inp.addEventListener("input", () => {
              setRows[idx][inp.getAttribute("data-field")] = inp.value;
              refreshPreview();
              persistDraft();
            });
          }
          const rmBtn = rowEl.querySelector("[data-rm-set]");
          rmBtn.addEventListener("click", () => {
            if (setRows.length > 1) {
              setRows.splice(idx, 1);
              renderSets();
              refreshPreview();
              persistDraft();
            }
          });
        }
      };

      toggleSetsBtn.addEventListener("click", () => {
        setsExpanded = !setsExpanded;
        syncSetsPanelVisibility();
        if (setsExpanded && !setRows[0].weight && wwIn.value) {
          setRows[0].weight = wwIn.value;
        }
        renderSets();
        refreshPreview();
        persistDraft();
      });

      addSetBtn.addEventListener("click", () => {
        const prev = setRows[setRows.length - 1] || { weight: "", reps: 5, rpe: "" };
        setRows.push({ weight: prev.weight, reps: prev.reps, rpe: prev.rpe });
        renderSets();
        refreshPreview();
        persistDraft();
      });

      exSel.addEventListener("change", () => {
        const nextExId = String(exSel.value);
        if (!isEditMode) {
          persistDraft(currentExId);
          currentExId = nextExId;
          const nextDraft = getLogDraft(block.id, currentExId);
          if (nextDraft) {
            applyDraft(nextDraft);
          } else {
            resetToCleanForm();
          }
          renderSets();
        }
        refreshPreview();
      });
      dateIn.addEventListener("change", () => {
        refreshPreview();
        persistDraft();
      });
      wwIn.addEventListener("input", () => {
        manualWorkingWeight = wwIn.value !== "";
        refreshPreview();
        persistDraft();
      });
      oneRmIn.addEventListener("input", () => {
        refreshPreview();
        persistDraft();
      });
      notesIn.addEventListener("input", () => {
        persistDraft();
      });

      discardBtn?.addEventListener("click", () => {
        clearLogDraft(block.id, currentExId);
        resetToCleanForm();
        renderSets();
        refreshPreview();
        showToast("Draft discarded");
      });

      if (isEditMode) {
        wwIn.value = editLog.working_weight != null ? String(editLog.working_weight) : "";
        manualWorkingWeight = editSetsRaw.length === 0 && wwIn.value !== "";
      } else {
        const existingDraft = getLogDraft(block.id, currentExId);
        if (existingDraft) {
          applyDraft(existingDraft);
          draftRestoredOnOpen = true;
          if (hasPreset) {
            showToast("Restored your saved draft");
          }
        } else if (hasPreset) {
          wwIn.value = String(preset.weight);
        } else {
          wwIn.value = "";
        }
      }
      renderSets();
      refreshPreview();

      root.querySelector("#lw-manage-logs")?.addEventListener("click", () => {
        persistDraft(currentExId);
        openLogHistoryModal(exSel.value, onSaved);
      });

      root.querySelector("#lw-delete-entry")?.addEventListener("click", async () => {
        const logId = editLog?.log_id ?? editLog?.id;
        if (!logId) return;
        const ok =
          typeof window !== "undefined" && typeof window.confirm === "function"
            ? window.confirm("Permanently delete this workout entry?")
            : true;
        if (!ok) return;
        try {
          await api.deleteWorkout(logId);
          suppressDraftClose = true;
          closeModal({ skipOnClose: true });
          showToast("Deleted workout entry");
          if (onSaved) await onSaved();
        } catch (err) {
          showToast(err.message || "Could not delete entry", true);
        }
      });

      root.querySelector("#log-workout-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const setsClean = setsExpanded
          ? setRows
              .filter((r) => Number(r.weight) > 0 && Number(r.reps) > 0)
              .map((r) => ({
                weight: Number(r.weight),
                reps: Number(r.reps),
                ...(r.rpe !== "" && Number(r.rpe) >= 1 && Number(r.rpe) <= 10 ? { rpe: Number(r.rpe) } : {}),
              }))
          : [];

        const payload = {
          block_exercise_id: String(exSel.value),
          log_date: dateIn.value || todayIso(),
          working_weight: wwIn.value !== "" ? Number(wwIn.value) : null,
          one_rm: oneRmIn.value !== "" ? Number(oneRmIn.value) : null,
          sets: setsClean,
          notes: notesIn.value.trim(),
        };

        try {
          if (isEditMode) {
            const logId = editLog.log_id ?? editLog.id;
            const saved = await api.updateWorkout(logId, payload);
            suppressDraftClose = true;
            closeModal({ skipOnClose: true });
            const exName = saved.exercise_name || getCard(exSel.value)?.name || "workout";
            showToast(saved.merged ? `Merged into ${exName} session` : `Updated ${exName}`);
          } else {
            const saved = await api.logWorkout(block.id, payload);
            suppressDraftClose = true;
            clearLogDraft(block.id, currentExId);
            closeModal({ skipOnClose: true });
            showToast(
              saved.merged
                ? saved.is_pr
                  ? `🏆 PR! Merged into ${saved.exercise_name} session`
                  : `Merged into ${saved.exercise_name} session`
                : saved.is_pr
                ? `🏆 PR! Logged ${saved.exercise_name}`
                : `Logged ${saved.exercise_name}`
            );
          }
          if (onSaved) await onSaved();
        } catch (err) {
          showToast(err.message, true);
        }
      });
    },
    {
      onClose: () => {
        if (isEditMode || suppressDraftClose || typeof persistDraftFn !== "function") return;
        const saved = persistDraftFn(currentExId);
        if (saved && !draftRestoredOnOpen) {
          showToast("Saved as draft");
        } else if (saved) {
          showToast("Draft updated");
        }
      },
    }
  );
}

export function openBodyweightModal(onSaved = null, editEntry = null) {
  const dash = state.cache.dashboard;
  const block = state.activeBlockDetail?.block || dash?.block;
  if (!block) return;
  const bwCard = dash?.bodyweight_card;
  const isEdit = Boolean(editEntry);
  const initDate = isEdit ? String(editEntry.date || editEntry.log_date || todayIso()).slice(0, 10) : todayIso();
  const suggested = isEdit
    ? editEntry.weight
    : bwCard?.latest_log?.weight ?? bwCard?.today_target ?? 68.0;
  const initNotes = isEdit ? String(editEntry.notes || "") : "";

  mountModal(
    `
      <div class="row-between">
        <h3 style="margin:0;font-size:18px;">${isEdit ? "Edit Bodyweight" : "Log Bodyweight"}</h3>
        <button class="btn-ghost btn-sm" data-close-modal>✕</button>
      </div>
      <form id="bw-form" style="display:flex;flex-direction:column;gap:12px;">
        ${
          bwCard?.today_target != null && !isEdit
            ? `<div class="card-subtle small">Today's target: <strong style="color:var(--mint)">${fmtKg(bwCard.today_target)}</strong></div>`
            : ""
        }
        <div class="grid-2">
          <div class="form-field">
            <label for="bw-date">Date</label>
            <input id="bw-date" type="date" value="${escapeHtml(initDate)}" required />
          </div>
          <div class="form-field">
            <label for="bw-weight">Bodyweight (kg)</label>
            <input id="bw-weight" type="number" step="0.1" min="25" max="350" value="${escapeHtml(suggested)}" required />
          </div>
        </div>
        <div class="form-field">
          <label for="bw-notes">Notes (optional)</label>
          <input id="bw-notes" type="text" placeholder="Morning weigh-in..." value="${escapeHtml(initNotes)}" />
        </div>
        <button type="submit" class="btn btn-primary btn-block">${isEdit ? "Save Changes" : "Save Bodyweight"}</button>
      </form>
    `,
    (root) => {
      root.querySelector("#bw-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api.logBodyweight(block.id, {
            log_date: root.querySelector("#bw-date").value,
            weight: Number(root.querySelector("#bw-weight").value),
            notes: root.querySelector("#bw-notes").value.trim(),
          });
          closeModal();
          showToast("Bodyweight logged!");
          if (onSaved) await onSaved();
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }
  );
}

export function openCreateBlockModal(onDone) {
  const exercises = [
    { name: "Squat", default_increment: 2.5, is_tracked: true },
    { name: "Bench", default_increment: 2.5, is_tracked: true },
    { name: "Deadlift", default_increment: 2.5, is_tracked: true },
  ];

  mountModal(
    `
      <div class="row-between">
        <h3 style="margin:0;font-size:18px;">New Training Block</h3>
        <button class="btn-ghost btn-sm" data-close-modal>✕</button>
      </div>
      <form id="cb-form" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-field">
          <label for="cb-name">Block Name</label>
          <input id="cb-name" type="text" required value="Strength Block" />
        </div>
        <div class="grid-3">
          <div class="form-field">
            <label for="cb-start">Start Date</label>
            <input id="cb-start" type="date" required value="${escapeHtml(todayIso())}" />
          </div>
          <div class="form-field">
            <label for="cb-weeks">Weeks</label>
            <input id="cb-weeks" type="number" min="1" max="52" value="14" required />
          </div>
          <div class="form-field">
            <label for="cb-goal">Sessions / wk</label>
            <input id="cb-goal" type="number" min="1" max="14" value="3" required />
          </div>
        </div>

        <label class="row-inline small" style="cursor:pointer;">
          <input type="checkbox" id="cb-bw" checked style="width:auto;" />
          <span>Track bodyweight target curve (0.1 kg steps)</span>
        </label>

        <div class="form-field">
          <label>Powerlifting Lifts</label>
          <div id="cb-ex-list" style="display:flex;flex-direction:column;gap:6px;"></div>
        </div>

        <button type="submit" class="btn btn-primary btn-block">Create Block</button>
      </form>
    `,
    (root) => {
      const listEl = root.querySelector("#cb-ex-list");
      listEl.innerHTML = exercises
        .map(
          (ex, i) => `
          <div class="row-between card-subtle" style="padding:8px 10px;gap:10px;">
            <span class="row-inline" style="gap:10px;min-width:0;">
              ${companionArtHtml(ex.name, "xs")}
              <span><strong>${escapeHtml(ex.name)}</strong> <span class="muted small">(step ${ex.default_increment} kg)</span></span>
            </span>
            <label class="toggle-switch">
              <input type="checkbox" role="switch" data-cb-track="${i}" checked aria-label="Track ${escapeHtml(ex.name)}" />
              <span class="toggle-track" aria-hidden="true"></span>
            </label>
          </div>
        `
        )
        .join("");
      for (const inp of listEl.querySelectorAll("[data-cb-track]")) {
        inp.addEventListener("change", () => {
          exercises[Number(inp.getAttribute("data-cb-track"))].is_tracked = inp.checked;
        });
      }

      root.querySelector("#cb-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          const detail = await api.createBlock({
            name: root.querySelector("#cb-name").value.trim(),
            start_date: root.querySelector("#cb-start").value,
            duration_weeks: Number(root.querySelector("#cb-weeks").value),
            weekly_session_goal: Number(root.querySelector("#cb-goal").value),
            track_bodyweight: root.querySelector("#cb-bw").checked,
            exercises,
          });
          closeModal();
          showToast(`Block "${detail.block.name}" created!`);
          if (onDone) await onDone(detail.block.id);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }
  );
}

function buildGroupedCheers(unreadIdSnapshot) {
  const groups = [];
  const byLog = new Map();
  for (const item of state.cheers?.items || []) {
    const key = String(item.workout_log_id);
    let grp = byLog.get(key);
    if (!grp) {
      grp = {
        workout_log_id: key,
        exercise_name: item.exercise_name || "Lift",
        exercise_slug: item.exercise_slug || "lift",
        primary_weight: item.primary_weight,
        log_date: item.log_date,
        reactor_name: item.reactor_name || "Partner",
        reactor_color: item.reactor_color || "#2DD4BF",
        latest_created_at: item.created_at,
        emojiSet: new Set(),
        hasNew: false,
      };
      byLog.set(key, grp);
      groups.push(grp);
    }
    if (item.emoji) grp.emojiSet.add(item.emoji);
    if (unreadIdSnapshot.has(String(item.id))) grp.hasNew = true;
  }

  return groups.map((g) => ({
    ...g,
    emojis: [...g.emojiSet].sort((a, b) => {
      const ia = REACTION_EMOJIS.indexOf(a);
      const ib = REACTION_EMOJIS.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    }),
  }));
}

export function openCheersModal(actions) {
  const unreadIdSnapshot = new Set(
    (state.cheers?.items || []).filter((i) => i.isUnread).map((i) => String(i.id))
  );

  const renderCheers = () => {
    const groups = buildGroupedCheers(unreadIdSnapshot);
    const bodyHtml = groups.length
      ? `
        <div style="display:flex;flex-direction:column;gap:8px;max-height:60vh;overflow-y:auto;">
          ${groups
            .map((g) => {
              const art = companionArtHtml(g.exercise_slug || g.exercise_name, "sm");
              const weightPart = g.primary_weight != null ? ` · ${escapeHtml(fmtKg(g.primary_weight))}` : "";
              const datePart = g.log_date ? ` · ${escapeHtml(fmtShortDate(g.log_date))}` : "";
              return `
                <div class="card-subtle cheer-item ${g.hasNew ? "is-new" : ""}">
                  ${art || avatarHtml(g.reactor_name, g.reactor_color)}
                  <div style="min-width:0;flex:1;">
                    <div class="row-between" style="gap:6px;">
                      <div style="font-size:13.5px;min-width:0;">
                        <strong>${escapeHtml(g.reactor_name)}</strong>
                        <span class="muted"> reacted </span>
                        <span class="cheer-emoji-row">${g.emojis.map(escapeHtml).join(" ")}</span>
                      </div>
                      ${g.hasNew ? `<span class="cheer-new-pill">New</span>` : ""}
                    </div>
                    <div class="row-between small dim" style="margin-top:2px;gap:8px;">
                      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                        your ${escapeHtml(g.exercise_name)}${weightPart}${datePart}
                      </span>
                      <span style="flex-shrink:0;">${escapeHtml(fmtRelativeTime(g.latest_created_at))}</span>
                    </div>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      `
      : `
        <div class="card-subtle small muted" style="line-height:1.5;">
          No partner cheers yet. When your partner reacts with emojis in their <strong>Partner</strong> tab,
          they appear right here and on your <strong>Today</strong> lift cards.
        </div>
      `;

    mountModal(
      `
        <div class="row-between">
          <div>
            <h3 style="margin:0;font-size:18px;">Partner Cheers</h3>
            <div class="small muted">Emoji reactions on your recent lifts</div>
          </div>
          <div class="row-inline" style="gap:6px;">
            <button type="button" class="btn btn-secondary btn-sm" id="ch-refresh">Refresh</button>
            <button type="button" class="btn-ghost btn-sm" data-close-modal aria-label="Close">✕</button>
          </div>
        </div>
        ${bodyHtml}
      `,
      (root) => {
        if (actions?.markCheersSeen) actions.markCheersSeen();
        root.querySelector("#ch-refresh")?.addEventListener("click", async () => {
          const btn = root.querySelector("#ch-refresh");
          if (btn) {
            btn.disabled = true;
            btn.textContent = "Checking…";
          }
          try {
            await actions?.refreshCheers?.();
            for (const item of state.cheers?.items || []) {
              if (item.isUnread) unreadIdSnapshot.add(String(item.id));
            }
            renderCheers();
          } catch (err) {
            showToast(err.message || "Could not refresh cheers", true);
            if (btn) {
              btn.disabled = false;
              btn.textContent = "Refresh";
            }
          }
        });
      }
    );
  };

  renderCheers();
}

export function openLogHistoryModal(initialExId = null, onChanged = null) {
  let filterExId = initialExId ? String(initialExId) : "all";

  const renderHistory = () => {
    const dash = state.cache.dashboard;
    const allLogs = dash?.recent_logs || [];
    const exercises = (state.activeBlockDetail?.exercises || []).filter((e) => e.is_tracked !== false);
    if (filterExId !== "all" && !exercises.some((e) => String(e.id) === filterExId)) {
      filterExId = "all";
    }

    const filtered =
      filterExId === "all"
        ? allLogs
        : allLogs.filter((l) => String(l.block_exercise_id) === filterExId);

    const pillsHtml = [
      `<button type="button" class="pill-btn ${filterExId === "all" ? "active" : ""}" data-lh-filter="all">All (${allLogs.length})</button>`,
      ...exercises.map((e) => {
        const cnt = allLogs.filter((l) => String(l.block_exercise_id) === String(e.id)).length;
        return `<button type="button" class="pill-btn ${filterExId === String(e.id) ? "active" : ""}" data-lh-filter="${escapeHtml(e.id)}">${escapeHtml(e.name)} (${cnt})</button>`;
      }),
    ].join("");

    const rowsHtml = filtered.length
      ? filtered
          .map((l) => {
            const val = l.working_weight ?? l.one_rm ?? l.estimated_1rm;
            return `
              <div class="card-subtle row-between" style="gap:10px;padding:10px 12px;">
                <div style="min-width:0;">
                  <div style="font-size:13.5px;">
                    <strong>${escapeHtml(l.exercise_name)}</strong>
                    <span class="num"> ${escapeHtml(fmtKg(val))}</span>
                    ${l.is_pr ? ` <span class="badge badge-pr">🏆 PR</span>` : ""}
                  </div>
                  <div class="dim small num">
                    Day ${l.day_number} · ${escapeHtml(l.log_date)}
                    ${(() => {
                      const ts = pickTopSet(l.sets);
                      return ts
                        ? ` · ${escapeHtml(fmtKg(ts.weight))} × ${escapeHtml(ts.reps)}${ts.rpe !== null ? ` @ RPE ${escapeHtml(ts.rpe)}` : ""}${countValidSets(l.sets) > 1 ? ` · ${countValidSets(l.sets)} sets` : ""}`
                        : "";
                    })()}
                    ${l.one_rm || l.estimated_1rm ? ` · ${l.one_rm ? "1RM" : "e1RM"} ${escapeHtml(fmtKg(l.one_rm || l.estimated_1rm))}` : ""}
                  </div>
                </div>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  data-lh-del="${escapeHtml(l.id)}"
                  style="color:var(--crimson);flex-shrink:0;"
                >
                  Delete
                </button>
              </div>
            `;
          })
          .join("")
      : `<div class="muted small">No recent entries match this filter.</div>`;

    mountModal(
      `
        <div class="row-between">
          <div>
            <h3 style="margin:0;font-size:18px;">Log History</h3>
            <div class="small muted">Review or permanently remove recent entries</div>
          </div>
          <button type="button" class="btn-ghost btn-sm" data-close-modal aria-label="Close">✕</button>
        </div>
        <div class="pill-scroll">${pillsHtml}</div>
        <div style="display:flex;flex-direction:column;gap:8px;max-height:55vh;overflow-y:auto;">
          ${rowsHtml}
        </div>
      `,
      (root) => {
        for (const btn of root.querySelectorAll("[data-lh-filter]")) {
          btn.addEventListener("click", () => {
            filterExId = btn.getAttribute("data-lh-filter") || "all";
            renderHistory();
          });
        }

        for (const btn of root.querySelectorAll("[data-lh-del]")) {
          btn.addEventListener("click", async () => {
            const logId = btn.getAttribute("data-lh-del");
            const log = allLogs.find((x) => String(x.id) === String(logId));
            const val = log ? log.working_weight ?? log.one_rm ?? log.estimated_1rm : null;
            const label = log ? `${log.exercise_name} (${fmtKg(val)}) on ${log.log_date}` : "this entry";
            if (!window.confirm(`Permanently delete ${label}? This removes the workout entry from your history.`)) {
              return;
            }
            btn.disabled = true;
            try {
              await api.deleteWorkout(logId);
              showToast("Workout entry deleted");
              if (onChanged) await onChanged();
              renderHistory();
            } catch (err) {
              btn.disabled = false;
              showToast(err.message || "Could not delete entry", true);
            }
          });
        }
      }
    );
  };

  renderHistory();
}
