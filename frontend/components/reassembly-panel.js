import {esc} from "../ui.js";
import {mountingRows} from "../tower-codes.js";
import {rackDrawing} from "./rack-drawing.js";
import {groupTag} from "./copper-tag.js";

const allSlots = [...mountingRows.flat(), "TEMP"];

function actualDrawing(state, chimes, groupMap) {
  const bySerial = new Map(chimes.map(chime => [chime.serial, chime]));
  const placements = Object.entries(state.actual_positions || {})
    .filter(([slot]) => slot !== "TEMP")
    .map(([slot, serial]) => ({
      slot,
      chime_serial: serial,
      name: bySerial.get(serial)?.name,
      frequency_group: groupMap.get(serial),
    }));
  const tempSerial = state.actual_positions?.TEMP;
  const temp = bySerial.get(tempSerial);
  return `<div class="actual-rack">
    ${rackDrawing({placements}, chimes, true)}
    <div class="mount-cell temp-cell" data-slot="TEMP">
      <div class="mount-hook" aria-hidden="true"></div>
      <span class="slot-label">临时位</span>
      <span class="filled-slot">${temp ? `${esc(temp.serial)} / ${esc(temp.name)}` : "空位"}</span>
      ${groupTag(groupMap.get(tempSerial))}
    </div>
  </div>`;
}

function stepLine(step) {
  const active = step.status === "claimed";
  const stale = ["invalid", "stopped", "blocked"].includes(step.status);
  return `<li class="move-step status-${esc(step.status)}" data-step-id="${esc(step.id)}"
    ${active ? 'aria-current="step"' : ""}>
    <b>第 ${esc(step.step_no)} 步</b>
    <span>${esc(step.chime_serial)}${step.name ? ` / ${esc(step.name)}` : ""}</span>
    <span class="move-route">${esc(step.from_slot === "TEMP" ? "临时位" : step.from_slot)}
      → ${esc(step.to_slot === "TEMP" ? "临时位" : step.to_slot)}</span>
    <em>${esc(step.status_label || step.status)}</em>
    ${step.invalid_reason ? `<small>${esc(step.invalid_reason)}</small>` : ""}
  </li>`;
}

function recountForm(plan, chimes, state) {
  const positions = state.actual_positions || {};
  return `<details class="actual-report" data-report-details open>
    <summary>报清实况 / 人工复点</summary>
    <form data-actual-report data-testid="actual-report-form">
      <div class="recount-grid">${allSlots.map(slot => `
        <label>${slot === "TEMP" ? "临时位" : slot}
          <select name="${esc(slot)}" aria-label="${slot === "TEMP" ? "临时位" : slot} 当前位置">
            <option value="">空位</option>
            ${chimes.map(chime => `<option value="${esc(chime.serial)}"
              ${positions[slot] === chime.serial ? "selected" : ""}>
              ${esc(chime.serial)} / ${esc(chime.name)}</option>`).join("")}
          </select>
        </label>`).join("")}
      </div>
      <label>实况备注<input name="note" maxlength="200" placeholder="例如：换班复点，临时位空置"></label>
      <button type="submit">提交复点实况</button>
    </form>
  </details>`;
}

export function reassemblyPanel(plan, chimes, groupMap, canOperate) {
  const state = plan.reassembly;
  if (!state) {
    return `<section class="move-planner" data-reassembly="${esc(plan.code)}"
    data-testid="reassembly-panel" data-plan-code="${esc(plan.code)}">
      <h3>最少搬动步骤</h3><p class="empty">回装步骤服务尚未就绪。</p></section>`;
  }
  const pending = state.counts?.pending ?? 0;
  const active = state.active_step;
  const needsReplan = ["needs_replan", "report_actual"].includes(state.status)
    || state.steps.some(step => step.status === "invalid" && state.steps.some(s => s.status === "done"));
  const blocked = state.blocked || state.status === "blocked";
  const groupingWarning = !state.grouping_current
    ? '<p class="flag">新测振已入账或分组待重算；请先在“测振条带”重算，再从复点位置接排。</p>' : "";
  const readiness = state.can_install
    ? '<p class="clearance">六支复点到位，并通过当前分组邻位检查。</p>'
    : `<p class="flag">尚未达到换在架案条件：六支需在目标挂位、临时位为空，并通过当前分组检查。</p>`;

  return `<section class="move-planner" data-reassembly="${esc(plan.code)}"
    data-testid="reassembly-panel" data-plan-code="${esc(plan.code)}">
    <h3>从实挂位到已审布置 · 最少搬动步骤</h3>
    <p class="move-rule">临时位只有一格；每步移一支到空位，并按当前测振分组避免新增同组邻位。每塔一次只领一步，确认断网可重试且不重复记步。</p>
    ${groupingWarning}
    ${blocked ? `<p class="rack-conflicts">已报停：${esc(state.blocked_reason || "找不到安全搬动路径")}</p>` : ""}
    <div class="move-boards">
      <div><h4>当前复点/实挂位</h4>${actualDrawing(state, chimes, groupMap)}</div>
      <div><h4>已审目标</h4>${rackDrawing(plan, chimes, true)}</div>
    </div>
    <ol class="move-steps" data-testid="move-steps">${state.steps.map(stepLine).join("") ||
      '<li class="empty">尚未排出搬动步骤。</li>'}</ol>
    ${canOperate ? `<div class="move-actions">
      <button type="button" data-plan-moves data-testid="plan-moves">${state.steps.length ? "从复点位置接排剩余步骤" : "排最少搬动步骤"}</button>
      <button type="button" data-claim-step data-testid="claim-step" ${active || !pending ? "disabled" : ""}>领取下一步（领取步骤，一次一支）</button>
      ${active ? `<article class="claimed-step" data-claimed="${esc(active.id)}">
        <p>已领第 ${esc(active.step_no)} 步：移 <b>${esc(active.chime_serial)}</b>
        从 <b>${esc(active.from_slot === "TEMP" ? "临时位" : active.from_slot)}</b>
        到 <b>${esc(active.to_slot === "TEMP" ? "临时位" : active.to_slot)}</b>。</p>
        <button type="button" data-confirm-step="${esc(active.id)}"
          data-testid="confirm-step" data-step-id="${esc(active.id)}">确认本步（断网重试不重复记步）</button>
      </article>` : ""}
      ${recountForm(plan, chimes, state)}
      <button type="button" data-stop-moves data-testid="stop-moves">走不通，报停</button>
      <span class="copper-status" data-move-status data-testid="move-status" role="status"></span>
    </div>` : ""}
    ${needsReplan && canOperate ? '<p class="flag">有未领步骤已失效；报清已领一步实况后，请点“从复点位置重新接排”。</p>' : ""}
    ${readiness}
  </section>`;
}
