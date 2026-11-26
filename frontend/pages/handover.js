import {can, esc} from "../ui.js";
import * as data from "../tower-api.js";
import {selectPlan, useTower} from "../tower-state.js";
import {fields, wireAction} from "../tower-format.js";
import {header, message, onTower} from "../components/catalogue-head.js";
import {planTag} from "../components/copper-tag.js";
import {rackDrawing} from "../components/rack-drawing.js";
import {reassemblyPanel} from "../components/reassembly-panel.js";

function refreshHandover(root) {
  return handover(root);
}

function wireReassembly(root, tower, plan) {
  const scope = root.querySelector(`[data-reassembly="${CSS.escape(plan.code)}"]`);
  if (!scope) return;
  const status = scope.querySelector("[data-move-status]");
  const rerender = () => refreshHandover(root);

  const planButton = scope.querySelector("[data-plan-moves]");
  if (planButton) wireAction(planButton, status, async () => {
    try {
      return await data.planReassembly(plan.code);
    } catch (error) {
      if (error.code === "reassembly_blocked" || error.data?.blocked) await rerender();
      throw error;
    }
  }, rerender);

  const claim = scope.querySelector("[data-claim-step]");
  if (claim && !claim.disabled) wireAction(claim, status, () => data.claimStep(plan.code), rerender);

  const confirm = scope.querySelector("[data-confirm-step]");
  if (confirm) {
    const stepId = confirm.dataset.confirmStep;
    const key = globalThis.crypto?.randomUUID?.()
      || `confirm-${plan.code}-${stepId}-${Date.now()}`;
    wireAction(confirm, status, () => data.confirmStep(stepId, {}, key), rerender);
  }

  const report = scope.querySelector("[data-actual-report]");
  if (report) {
    const key = globalThis.crypto?.randomUUID?.()
      || `report-${plan.code}-${Date.now()}`;
    wireAction(report, status, () => {
      const values = fields(report);
      const note = values.note || "";
      delete values.note;
      return data.reportActual(tower.code, {actual: values, note}, key);
    }, rerender);
  }

  const stop = scope.querySelector("[data-stop-moves]");
  if (stop) wireAction(stop, status, () => data.stopReassembly(tower.code), rerender);
}

export async function handover(root) {
  const towers = await data.towers();
  const tower = useTower(towers);
  if (!tower) {
    root.innerHTML = "<h1>回装单</h1><p>先登记钟塔。</p>";
    return;
  }
  const [plans, chimes, run] = await Promise.all([
    data.listPlans(tower.code),
    data.catalogue(tower.code),
    data.grouping(tower.code).catch(() => null),
  ]);
  const groupMap = new Map((run?.members ?? []).map(member =>
    [member.chime_serial, member.frequency_group]));
  const current = plans.find(item => item.status === "installed");
  const approved = plans.filter(item => item.status === "approved");
  const retired = plans.filter(item => item.status === "retired");
  const operator = can("operator", "admin");
  root.innerHTML = `${header("回装单", "从实挂位领一步、复点确认，六支到位并通过当前分组检查后换在架案。", tower, towers)}
    <div class="handover-layout"><section class="install-certificate">
      <h2>当前在架</h2>${current ? `<p><b>${esc(current.code)}</b> ${planTag(current.status)}</p>
        ${rackDrawing(current, chimes, true)}<p class="inspection-note">${esc(current.inspection_note)}</p>`
        : '<p class="empty">当前没有回装记录。</p>'}</section>
      <aside><h2>待回装</h2>${approved.map(item =>
        `<article class="handover-sheet">
          <p><a href="#rack" data-show="${esc(item.code)}">${esc(item.code)}</a> ${planTag(item.status)}</p>
          ${reassemblyPanel(item, chimes, groupMap, operator)}
          ${operator ? `<form data-install="${esc(item.code)}" data-testid="install-form" data-plan-code="${esc(item.code)}">
          <label>现场复点备注<textarea name="note" minlength="8" maxlength="200" required
            placeholder="六支复点到位后写明现场情况"></textarea></label>
          <button type="submit" data-install-button data-testid="install-button">登记回装并换在架案</button></form>` : ""}${message}</article>`
      ).join("") || "<p>暂无完成审定的案卷。</p>"}
      ${retired.length ? `<h2>旧布置</h2><ul class="old-racks">${retired.map(item =>
        `<li><a href="#rack" data-show="${esc(item.code)}">${esc(item.code)}</a> ${planTag(item.status)}</li>`).join("")}</ul>` : ""}
      </aside></div>`;

  approved.forEach(item => wireReassembly(root, tower, item));
  root.querySelectorAll("[data-install]").forEach(form => wireAction(
    form, form.parentElement.querySelector("[data-action-status]"),
    () => data.install(form.dataset.install, fields(form).note), () => handover(root)
  ));
  root.querySelectorAll("[data-show]").forEach(link => link.addEventListener("click", () => selectPlan(link.dataset.show)));
  onTower(root, handover);
}
