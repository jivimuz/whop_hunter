"""Optional Lightweight Local Dashboard for Whop Hunter (FastAPI).

Displays live worker status, active/completed tasks, pending submissions,
ranked campaigns, strict-stage earnings, recent activity, and error logs,
plus Pause / Resume / Stop control endpoints.

The core Whop Hunter agent works completely without running this dashboard.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from revenue_tracker import RevenueTracker
from scheduler import AutonomousWorker
from whop_hunter.config import Config
from whop_hunter.storage import Storage

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Whop Hunter — Autonomous Worker Dashboard</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e; --accent:#f59e0b; --green:#2ea043; --red:#f85149; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); padding:24px; }
  header { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:12px; border-bottom:1px solid var(--border); padding-bottom:16px; margin-bottom:20px; }
  h1 { margin:0; font-size:22px; }
  .badge { padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; background:#1f2937; border:1px solid var(--border); }
  .controls button { background:#21262d; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:7px 14px; cursor:pointer; margin-left:6px; font-weight:600; }
  .controls button:hover { border-color:var(--accent); }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin-bottom:20px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; }
  .label { font-size:12px; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
  .val { font-size:24px; font-weight:700; margin-top:6px; }
  .sub { font-size:12px; color:var(--muted); margin-top:4px; }
  .two-col { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:16px; }
  @media (max-width: 900px) { .two-col { grid-template-columns:1fr; } }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:8px; border-bottom:1px solid var(--border); }
  th { color:var(--muted); font-weight:600; }
  .err { color:var(--red); }
  .ok { color:var(--green); }
</style>
</head>
<body>
<header>
  <div>
    <h1>Whop Hunter</h1>
    <span class="sub">Autonomous Whop &amp; Content Rewards Campaign Worker</span>
  </div>
  <div class="controls">
    <span id="worker-badge" class="badge">status: loading...</span>
    <button onclick="ctrl('resume')">Resume</button>
    <button onclick="ctrl('pause')">Pause</button>
    <button onclick="ctrl('stop')">Stop</button>
    <button onclick="refresh()">Refresh</button>
  </div>
</header>

<section class="grid" id="kpi-grid"></section>

<section class="two-col">
  <div class="card">
    <div class="label">Top Ranked Eligible Campaigns</div>
    <table id="campaigns-tbl"><thead><tr><th>Score</th><th>Campaign</th><th>Type</th><th>Model</th><th>Budget Left</th></tr></thead><tbody></tbody></table>
  </div>
  <div class="card">
    <div class="label">Task Queue &amp; Submissions</div>
    <table id="tasks-tbl"><thead><tr><th>ID</th><th>Type</th><th>Status</th><th>Step</th><th>Retries</th></tr></thead><tbody></tbody></table>
  </div>
</section>

<section class="two-col">
  <div class="card">
    <div class="label">Recent Activity</div>
    <table id="activity-tbl"><thead><tr><th>Time</th><th>Component</th><th>Event</th></tr></thead><tbody></tbody></table>
  </div>
  <div class="card">
    <div class="label">Error Logs</div>
    <table id="errors-tbl"><thead><tr><th>Time</th><th>Component</th><th>Details</th></tr></thead><tbody></tbody></table>
  </div>
</section>

<script>
async function ctrl(action) {
  await fetch('/api/worker/' + action, { method: 'POST' });
  await refresh();
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
async function refresh() {
  const res = await fetch('/api/overview');
  const d = await res.json();
  const ws = d.status.worker_state || {};
  document.getElementById('worker-badge').textContent = `status: ${ws.status || 'unknown'} (${ws.mode || 'manual'})`;

  const e = d.earnings.earnings_usd;
  const p = d.earnings.profitability;
  const q = d.status.queue_counts;
  document.getElementById('kpi-grid').innerHTML = `
    <div class="card"><div class="label">Actual Paid Out</div><div class="val ok">$${e.actual_completed_payouts.toFixed(2)}</div><div class="sub">Net Profit: $${p.net_profit_actual_usd.toFixed(2)}</div></div>
    <div class="card"><div class="label">Approved / Cleared</div><div class="val">$${(e.approved_rewards + e.cleared_cr_balance).toFixed(2)}</div><div class="sub">Estimated (unapproved): $${e.estimated_unapproved.toFixed(2)}</div></div>
    <div class="card"><div class="label">Campaigns Eligible</div><div class="val">${d.status.campaigns_eligible} / ${d.status.campaigns_total}</div><div class="sub">Pending subs: ${d.earnings.funnel.submissions_pending}</div></div>
    <div class="card"><div class="label">Task Queue</div><div class="val">${q.active} active / ${q.queued} queued</div><div class="sub">Completed: ${q.completed} · Waiting approval: ${q.ready_for_approval}</div></div>
  `;

  document.querySelector('#campaigns-tbl tbody').innerHTML = (d.top_campaigns || []).map(c =>
    `<tr><td><b>${(c.score ?? 0).toFixed(1)}</b></td><td>${esc(c.name)}</td><td>${esc(c.task_type)}</td><td>${esc(c.payment_model)}</td><td>${c.budget_remaining_usd != null ? '$'+c.budget_remaining_usd.toLocaleString() : '—'}</td></tr>`
  ).join('') || '<tr><td colspan="5">No eligible campaigns discovered yet.</td></tr>';

  document.querySelector('#tasks-tbl tbody').innerHTML = (d.tasks || []).map(t =>
    `<tr><td>#${t.id}</td><td>${esc(t.task_type)}</td><td>${esc(t.status)}</td><td>${esc(t.checkpoint_step)}</td><td>${t.retry_count}</td></tr>`
  ).join('') || '<tr><td colspan="5">No tasks in queue.</td></tr>';

  document.querySelector('#activity-tbl tbody').innerHTML = (d.recent_activity || []).slice(0, 12).map(a =>
    `<tr><td>${esc(a.created_at)}</td><td>${esc(a.component)}</td><td>${esc(a.event)}</td></tr>`
  ).join('') || '<tr><td colspan="3">No recent activity.</td></tr>';

  document.querySelector('#errors-tbl tbody').innerHTML = (d.errors || []).slice(0, 12).map(a =>
    `<tr class="err"><td>${esc(a.created_at)}</td><td>${esc(a.component)}</td><td>${esc(a.event)}: ${esc(JSON.stringify(a.details))}</td></tr>`
  ).join('') || '<tr><td colspan="3">No errors recorded.</td></tr>';
}
refresh();
setInterval(refresh, 15000);
</script>
</body>
</html>
"""


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or Config.load()
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    worker = AutonomousWorker(cfg, storage)
    revenue = RevenueTracker(cfg, storage)

    app = FastAPI(title="Whop Hunter Dashboard", version="1.0.0")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return DASHBOARD_HTML

    @app.get("/api/overview")
    def overview() -> dict[str, Any]:
        return {
            "status": worker.status(),
            "earnings": revenue.summarize(period="all"),
            "top_campaigns": storage.list_campaigns(eligible_only=True, limit=15),
            "tasks": storage.list_tasks(limit=25),
            "submissions": storage.list_submissions(limit=25),
            "recent_activity": storage.get_recent_activity(limit=25),
            "errors": storage.get_recent_activity(limit=25, level="ERROR"),
        }

    @app.post("/api/worker/pause")
    def api_pause() -> dict[str, Any]:
        return worker.pause()

    @app.post("/api/worker/resume")
    def api_resume() -> dict[str, Any]:
        return worker.resume()

    @app.post("/api/worker/stop")
    def api_stop() -> dict[str, Any]:
        return worker.stop(emergency=False)

    return app
