"""S4-07: bounded revision workflow for structured integration findings."""
import json
import uuid
from pathlib import PurePosixPath


def merge_files(files, incoming, category):
    """Keep the earlier file at its original path, preserve the later one separately."""
    collisions = []
    for path, content in incoming.items():
        path = str(PurePosixPath(path.replace('\\', '/').strip()))
        if path == '.' or not path or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts:
            continue
        if path not in files:
            files[path] = content
            continue
        p = PurePosixPath(path)
        index = 1
        while True:
            suffix = f'.{category}-collision' + (f'-{index}' if index > 1 else '')
            alternate = str(p.with_name(p.stem + suffix + p.suffix))
            if alternate not in files and alternate not in incoming:
                break
            index += 1
        files[alternate] = content
        collisions.append(f'File collision: {path}; {category} output kept as {alternate}')
    return collisions


def _ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS conflicts (
        id INTEGER PRIMARY KEY, requirement_id INTEGER NOT NULL REFERENCES requirements(id) ON DELETE CASCADE,
        check_key TEXT NOT NULL, category TEXT NOT NULL, problem TEXT NOT NULL,
        status TEXT NOT NULL, history TEXT NOT NULL,
        UNIQUE(requirement_id, check_key, problem))''')


def conflict_records(conn, req):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflicts'").fetchone():
        return []
    return [dict(id=r[0], check=r[1], category=r[2], problem=r[3], status=r[4], history=json.loads(r[5]))
            for r in conn.execute('SELECT id,check_key,category,problem,status,history FROM conflicts WHERE requirement_id=? ORDER BY id', (req,))]


def _add(conn, req, key, category, problem, status):
    history = ['detected'] if status == 'detected' else ['detected', status]
    conn.execute('INSERT OR IGNORE INTO conflicts(requirement_id,check_key,category,problem,status,history) VALUES(?,?,?,?,?,?)',
                 (req, key, category, problem, status, json.dumps(history)))


def _transition(conn, record, status):
    if record['status'] != status:
        conn.execute('UPDATE conflicts SET status=?,history=? WHERE id=?',
                     (status, json.dumps(record['history'] + [status]), record['id']))


def _findings(message):
    details = message.get('details') or {}
    checks = {c['key']: c for c in details.get('checks', []) if isinstance(c, dict) and 'key' in c}
    result = []
    for key, check in checks.items():
        for problem in check.get('problems', []):
            owner = {'endpoints': 'frontend', 'tables': 'backend', 'port': 'frontend',
                     'get': 'backend', 'tests': 'testing'}.get(key)
            if key == 'endpoints' and 'ENDPOINTS' in problem and problem.startswith('backend/'):
                owner = 'backend'
            if key == 'port' and problem.startswith('backend '):
                owner = 'backend'
            if key == 'tests' and not any(token in problem.lower() for token in (
                    'missing endpoint', 'wrong http method', 'missing function', 'missing app symbol',
                    'importerror', 'modulenotfounderror', 'attributeerror', 'nameerror',
                    'http error 404', 'http error 405')):
                # Do not weaken valid assertions just to make a broken backend pass.
                owner = 'manual'
            if owner:
                result.append((key, owner, problem))
    return checks, result, details.get('file_collisions', [])


def _requeue(conn, row, problems):
    """Reuse the pipeline step, but use a fresh wire ID so late results cannot win."""
    task_row, category, description, route_id, agent_id, raw, agent_name = row
    payload = json.loads(raw)
    new_id = str(uuid.uuid4())
    payload['task_id'] = new_id
    payload['description'] = description + ('\nS4-07 REVISION: fix the following conflicts without changing upstream contracts:\n' + '\n'.join(problems) if problems else '')
    # S4-06: revizyon turunda önceki başarısız aktarım metadata'sı taşınmasın
    ctx = payload.get('context')
    if isinstance(ctx, dict):
        for stale_key in ('reassigned_from', 'previous_error', 'excluded_agents', 'reclaim_count'):
            ctx.pop(stale_key, None)
    # Team mode must route new work via the pool, rather than an individual pool member.
    if agent_name.startswith('ekip/'):
        pool = conn.execute("SELECT id FROM agents WHERE agent_name='ekip'").fetchone()
        if pool:
            agent_id = pool[0]
    conn.execute("UPDATE tasks SET task_id=?, status='pending' WHERE id=?", (new_id, task_row))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(task_routing)")}
    if 'attempt_kind' in cols and 'reassigned_from_agent_id' in cols:
        conn.execute(
            "UPDATE task_routing SET agent_id=?,payload=?,dispatch_status='pending',sent_at=NULL,"
            "error_message=NULL,attempt_kind='initial',reassigned_from_agent_id=NULL WHERE id=?",
            (agent_id, json.dumps(payload, ensure_ascii=False), route_id),
        )
    else:
        conn.execute(
            "UPDATE task_routing SET agent_id=?,payload=?,dispatch_status='pending',sent_at=NULL,error_message=NULL WHERE id=?",
            (agent_id, json.dumps(payload, ensure_ascii=False), route_id),
        )


def record_collisions(conn, req, collisions):
    if collisions:
        _ensure(conn)
        for warning in collisions:
            _add(conn, req, 'collision', 'files', str(warning), 'resolved')


def plan_resolution(conn, message, req):
    """Called after saving an integration result, before dispatching ready tasks."""
    checks, findings, collisions = _findings(message)
    if not checks and not collisions:
        return
    _ensure(conn)
    previous = conflict_records(conn, req)
    record_collisions(conn, req, collisions)
    if any(r['check'] != 'collision' for r in previous):
        active = {(key, problem) for key, _, problem in findings}
        for record in previous:
            if record['status'] == 'sent back':
                check = checks.get(record['check'], {})
                resolved = check.get('status') == 'pass'
                _transition(conn, record, 'resolved' if resolved and (record['check'], record['problem']) not in active else 'unresolved')
        for key, category, problem in findings:
            _add(conn, req, key, category, problem, 'unresolved')
        conn.commit()
        return
    if not findings:
        conn.commit()
        return
    rows = conn.execute('''SELECT t.id,t.category,t.description,tr.id,tr.agent_id,tr.payload,a.agent_name
        FROM tasks t JOIN task_routing tr ON tr.id=(SELECT MAX(id) FROM task_routing WHERE task_id=t.id)
        JOIN agents a ON a.id=tr.agent_id WHERE t.requirement_id=?''', (req,)).fetchall()
    by_category = {r[1]: r for r in rows}
    grouped = {}
    for key, category, problem in findings:
        _add(conn, req, key, category, problem, 'detected')
        if category in by_category:
            grouped.setdefault(category, []).append(problem)
    # A backend revision can invalidate both consumers. Regenerate them after it.
    if 'backend' in grouped:
        for category in ('frontend', 'testing'):
            if category in by_category:
                grouped.setdefault(category, ['Backend was revised; regenerate against the updated backend contract.'])
    if 'integration' not in by_category or not grouped:
        for record in conflict_records(conn, req):
            if record['status'] == 'detected':
                _transition(conn, record, 'unresolved')
        conn.commit()
        return
    for category, problems in grouped.items():
        _requeue(conn, by_category[category], problems)
    _requeue(conn, by_category['integration'], [])
    for record in conflict_records(conn, req):
        if record['status'] == 'detected':
            _transition(conn, record, 'sent back' if record['category'] in grouped else 'unresolved')
    conn.commit()


def finalize_if_stopped(conn, req):
    records = conflict_records(conn, req)
    if not records:
        return False
    pending = conn.execute("SELECT 1 FROM tasks WHERE requirement_id=? AND status IN ('pending','in_progress')", (req,)).fetchone()
    changed = False
    if not pending:
        for record in records:
            if record['status'] in ('detected', 'sent back'):
                _transition(conn, record, 'unresolved')
                changed = True
        if changed:
            conn.commit()
    return changed


def report_section(records):
    if not records:
        return ''
    return '\n## Conflict resolution (S4-07)\n\n' + '\n'.join(
        f"- **{r['status']}** | {r['category']} | {r['problem']} | {' → '.join(r['history'])}" for r in records) + '\n'
