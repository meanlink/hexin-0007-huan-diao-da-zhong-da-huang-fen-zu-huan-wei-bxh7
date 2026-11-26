import {api} from "./ui.js";

const prefix = tower => `/towers/${encodeURIComponent(tower)}`;
const planRoute = code => `/plans/${encodeURIComponent(code)}`;
const sweepRoute = serial => `/chimes/${encodeURIComponent(serial)}/sweeps`;
export const towers = () => api("/towers");
export const catalogue = tower => api(prefix(tower) + "/chimes");
export const scans = tower => api(prefix(tower) + "/sweeps");
export const history = serial => api(sweepRoute(serial));
export const createSweep = (serial, record) => api(sweepRoute(serial), {method: "POST", body: record});
export const grouping = tower => api(prefix(tower) + "/resonance");
export const compute = tower => api(prefix(tower) + "/resonance", {method: "POST"});
export const listPlans = tower => api(prefix(tower) + "/plans");
export const createPlan = (tower, code) => api(prefix(tower) + "/plans", {method: "POST", body: {code}});
export const saveMounts = (code, placements) => api(planRoute(code) + "/placements", {method: "PUT", body: {placements}});
export const assess = code => api(planRoute(code) + "/assessment");
export const approve = code => api(planRoute(code) + "/approve", {method: "POST"});
export const install = (code, note, extra = {}) => api(planRoute(code) + "/install", {
  method: "POST",
  body: {note, ...extra.body},
  headers: extra.idempotencyKey ? {"Idempotency-Key": extra.idempotencyKey} : undefined,
});

export const reassembly = tower => api(prefix(tower) + "/reassembly");
export const planReassembly = (code, actual) => api(planRoute(code) + "/reassembly/plan", {
  method: "POST",
  body: actual ? {actual} : {},
});
export const steps = code => api(planRoute(code) + "/steps");
export const claimStep = code => api(planRoute(code) + "/steps/claim", {method: "POST", body: {}});
export const claimTowerStep = tower => api(prefix(tower) + "/steps/claim", {method: "POST", body: {}});
export const confirmStep = (stepId, payload = {}, idempotencyKey) => api(`/steps/${encodeURIComponent(stepId)}/confirm`, {
  method: "POST",
  body: payload,
  headers: idempotencyKey ? {"Idempotency-Key": idempotencyKey} : undefined,
});
export const confirmPlanStep = (code, stepId, payload = {}, idempotencyKey) =>
  api(planRoute(code) + `/steps/${encodeURIComponent(stepId)}/confirm`, {
    method: "POST",
    body: payload,
    headers: idempotencyKey ? {"Idempotency-Key": idempotencyKey} : undefined,
  });
export const reportActual = (tower, payload, idempotencyKey) => api(prefix(tower) + "/recheck", {
  method: "POST",
  body: payload,
  headers: idempotencyKey ? {"Idempotency-Key": idempotencyKey} : undefined,
});
export const stopReassembly = tower => api(prefix(tower) + "/reassembly/stop", {method: "POST", body: {}});
