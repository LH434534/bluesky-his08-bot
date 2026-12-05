"""Watchdog do bot: garante que o bluesky-bot (e o telegram-bot) rodem
mesmo quando o cron do GitHub falha ou uma run morre sem ninguém ver.

Roda por cron a cada 15 min (workflow watchdog.yml) e, para cada workflow:
  - se há run em andamento -> não faz nada;
  - se houve run bem-sucedida recente -> não faz nada;
  - se as últimas 3 runs falharam -> NÃO dispara em loop, abre/atualiza
    uma issue de alerta no repo;
  - caso contrário -> dispara o workflow via workflow_dispatch.

Uso:
    python3 watchdog.py                  # verificação completa
    python3 watchdog.py --dry-run        # só leitura: imprime a decisão
    python3 watchdog.py --report-failure workflow.yml <run_id> <run_url>
        # chamado pelo job if: failure() do workflow.yml

Só usa stdlib. Token via env GITHUB_TOKEN, repo via GITHUB_REPOSITORY.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
DEFAULT_REPO = "LH434534/bluesky-his08-bot"

# (workflow, minutos sem sucesso que disparam, título da issue de alerta)
WATCHED = (
    ("workflow.yml", 30, "[watchdog] bluesky-bot parado"),
    ("telegram.yml", 120, "[watchdog] telegram-bot parado"),
)
FAIL_STREAK_ALERT = 3
RUNS_PER_PAGE = 5
ALERT_COMMENT_MIN_GAP_MIN = 30  # não comenta na mesma issue 2x em < 30 min


def parse_ts(s):
    """'2026-12-05T01:16:24Z' -> datetime com tz."""
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def decide(runs, now, fresh_min):
    """Decisão pura e testável.

    runs: lista de dicts {"id", "status", "conclusion", "created_at": datetime},
    ordenada da mais recente para a mais antiga.
    Retorna (ação, motivo) com ação em {"dispatch", "skip", "alert"}.
    """
    if not runs:
        return ("dispatch", "nenhuma run encontrada")
    for r in runs:
        if r.get("status") in ("in_progress", "queued", "waiting", "requested"):
            return ("skip", f"run {r.get('id')} em andamento")
    for r in runs:
        if r.get("conclusion") == "success":
            age = now - r["created_at"]
            if age <= timedelta(minutes=fresh_min):
                return ("skip", f"sucesso há {int(age.total_seconds() // 60)} min")
            break
    streak = 0
    for r in runs:
        if r.get("status") != "completed":
            continue
        if r.get("conclusion") == "failure":
            streak += 1
        else:
            break
    if streak >= FAIL_STREAK_ALERT:
        return ("alert", f"{streak} falhas seguidas, sem disparar em loop")
    return ("dispatch", "sem sucesso recente e sem run em andamento")


def _headers(token):
    return {
        "Accept": "application/vnd.github+json",
        "User-Agent": "bluesky-watchdog",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def gh(token, method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers=_headers(token))
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw) if raw else {}
        except Exception:
            return e.code, {"message": raw[:200]}


def list_runs(token, repo, workflow):
    code, data = gh(token, "GET",
                    f"/repos/{repo}/actions/workflows/{workflow}/runs?per_page={RUNS_PER_PAGE}")
    if code != 200:
        print(f"[watchdog] listar runs de {workflow} falhou: {code} {data}")
        return []
    runs = []
    for r in data.get("workflow_runs", []):
        runs.append({
            "id": r.get("id"),
            "status": r.get("status"),
            "conclusion": r.get("conclusion"),
            "created_at": parse_ts(r["created_at"]),
            "html_url": r.get("html_url"),
        })
    return runs


def dispatch(token, repo, workflow):
    code, data = gh(token, "POST",
                    f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
                    {"ref": "main"})
    if code in (201, 204):
        print(f"[watchdog] dispatch de {workflow} OK ({code})")
        return True
    print(f"[watchdog] dispatch de {workflow} falhou: {code} {data}")
    return False


def _should_comment(updated_at, now, gap_min=ALERT_COMMENT_MIN_GAP_MIN):
    """Evita spam de comentários: só comenta se a issue não foi atualizada recentemente."""
    if not updated_at:
        return True
    return (now - parse_ts(updated_at)) >= timedelta(minutes=gap_min)


def alert_issue(token, repo, title, body):
    """Abre a issue de alerta ou comenta na existente (sem duplicar)."""
    code, issues = gh(token, "GET", f"/repos/{repo}/issues?state=open&per_page=100")
    if code != 200:
        print(f"[watchdog] listar issues falhou: {code} {issues}")
        return False
    for iss in issues:
        if iss.get("title") == title:
            if not _should_comment(iss.get("updated_at"), datetime.now(timezone.utc)):
                print(f"[watchdog] issue #{iss['number']} atualizada há pouco — sem novo comentário")
                return True
            code, _ = gh(token, "POST",
                         f"/repos/{repo}/issues/{iss['number']}/comments",
                         {"body": body})
            print(f"[watchdog] comentário na issue #{iss['number']} ({code})")
            return code in (200, 201)
    code, resp = gh(token, "POST", f"/repos/{repo}/issues",
                    {"title": title, "body": body})
    if code in (200, 201):
        print(f"[watchdog] issue criada: {resp.get('html_url', '')}")
        return True
    print(f"[watchdog] criar issue falhou: {code} {resp}")
    return False


def report_failure(token, repo, workflow, run_id, run_url):
    """Chamado pelo job if: failure() — uma issue rolante, um comentário por falha."""
    title = "[falha] bluesky-bot" if workflow == "workflow.yml" else "[falha] telegram-bot"
    body = (f"Run falhou: {run_url}\n\n"
            f"Workflow: {workflow} — run {run_id}.\n"
            f"Cheque os logs da run; o watchdog não dispara o bot enquanto houver 3 falhas seguidas.")
    return alert_issue(token, repo, title, body)


def check_workflow(token, repo, workflow, fresh_min, alert_title, dry_run, now):
    runs = list_runs(token, repo, workflow)
    action, reason = decide(runs, now, fresh_min)
    print(f"[watchdog] {workflow}: {action} — {reason}")
    if action == "dispatch":
        if dry_run:
            print(f"[watchdog] (dry-run) dispararia {workflow}")
            return action
        dispatch(token, repo, workflow)
    elif action == "alert":
        links = "\n".join(f"- {r['html_url']} ({r['status']}/{r['conclusion']})"
                           for r in runs[:FAIL_STREAK_ALERT])
        body = (f"O watchdog detectou {reason} em {workflow}.\n\n"
                f"Últimas runs:\n{links}\n\n"
                f"O bot NÃO foi disparado automaticamente para não girar em loop. "
                f"Alguém precisa olhar os logs e corrigir.")
        if dry_run:
            print(f"[watchdog] (dry-run) abriria/atualizaria issue: {alert_title}")
            return action
        alert_issue(token, repo, alert_title, body)
    return action


def main(argv):
    dry_run = "--dry-run" in argv or os.environ.get("WATCHDOG_DRY_RUN", "").lower() in ("1", "true", "yes", "sim")
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO).strip()
    if "--report-failure" in argv:
        i = argv.index("--report-failure")
        try:
            workflow, run_id, run_url = argv[i + 1], argv[i + 2], argv[i + 3]
        except IndexError:
            print("uso: watchdog.py --report-failure <workflow> <run_id> <run_url>")
            return 2
        if not token:
            print("[watchdog] sem GITHUB_TOKEN — não foi possível reportar")
            return 2
        ok = report_failure(token, repo, workflow, run_id, run_url)
        return 0 if ok else 1
    if not token:
        print("[watchdog] sem GITHUB_TOKEN — nada a fazer")
        return 2
    now = datetime.now(timezone.utc)
    for workflow, fresh_min, alert_title in WATCHED:
        check_workflow(token, repo, workflow, fresh_min, alert_title, dry_run, now)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
