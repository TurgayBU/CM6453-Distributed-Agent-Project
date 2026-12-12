"""S4-07: bounded revision workflow for structured integration findings."""
import json
import re
import sqlite3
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


def _norm(name):
    name = re.sub(r'[^a-z0-9]', '', str(name).lower())
    return name[:-2] if name.endswith('es') and len(name) > 4 else name[:-1] if name.endswith('s') else name


def _schema_tables(conn, req):
    """Veritabanı adımının ürettiği şemadaki tablo adları (normalize edilmiş)."""
    try:
        row = conn.execute(
            "SELECT r.output FROM task_results r JOIN tasks t ON t.id = r.task_id "
            "WHERE t.requirement_id = ? AND t.category = 'database' AND r.result_status = 'done' "
            "ORDER BY r.id DESC LIMIT 1", (req,)).fetchone()
        files = json.loads(row[0]) if row and row[0] else {}
    except (sqlite3.Error, ValueError, TypeError):
        return set()
    sql = ' '.join(v for k, v in (files.items() if isinstance(files, dict) else [])
                   if str(k).endswith('.sql') and isinstance(v, str))
    return {_norm(t) for t in re.findall(r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?(\w+)',
                                          sql, flags=re.I)}


ENDPOINT_CALL = re.compile(r'^frontend\s+[A-Z]+\s+(/api/[^\s,]+)')


def _resource(path):
    parts = str(path).split('/')
    return _norm(parts[2]) if len(parts) > 2 and parts[1] == 'api' else ''


def _backend_resources(conn, req):
    """Backend'in ENDPOINTS'indeki kaynaklar (/api/<kaynak>/..., normalize edilmiş)."""
    try:
        row = conn.execute(
            "SELECT r.output FROM task_results r JOIN tasks t ON t.id = r.task_id "
            "WHERE t.requirement_id = ? AND t.category = 'backend' AND r.result_status = 'done' "
            "ORDER BY r.id DESC LIMIT 1", (req,)).fetchone()
        files = json.loads(row[0]) if row and row[0] else {}
    except (sqlite3.Error, ValueError, TypeError):
        return set()
    code = ' '.join(v for k, v in (files.items() if isinstance(files, dict) else [])
                    if str(k).endswith('.py') and isinstance(v, str))
    # ENDPOINTS = [{"method": "GET", "path": "/api/books", ...}, ...]
    paths = re.findall(r'["\']path["\']\s*:\s*["\'](/api/[^"\']+)', code)
    return {_resource(p) for p in paths} - {''}


ENDPOINT_METHOD = re.compile(r'^frontend\s+([A-Z]+)\s+(/api/[^\s,]+)')


def _route(method, path):
    """("POST", "/api/members/<id>") ve ("POST", "/api/members/*") aynı rota sayılır."""
    parts = [p for p in str(path).split('?')[0].split('/') if p]
    return method.upper(), '/'.join('*' if (p.startswith('<') or p == '*' or p.isdigit()) else p.lower()
                                    for p in parts)


def _contract_routes(conn, req):
    """Planın sözleşmesindeki uçlar (yöntem, normalize yol)."""
    try:
        row = conn.execute("SELECT plan FROM build_plans WHERE requirement_id = ?", (req,)).fetchone()
        plan = json.loads(row[0]) if row and row[0] else {}
    except (sqlite3.Error, ValueError, TypeError):
        return set()
    eps = ((plan.get('contract') or {}).get('endpoints') or []) if isinstance(plan, dict) else []
    return {_route(e.get('method', ''), e.get('path', '')) for e in eps if isinstance(e, dict)}


def _blame_backend_for_contract_endpoints(findings, contract):
    """Frontend sözleşmede tanımlı bir ucu çağırıyorsa ve backend'de yoksa eksik olan backend'dir.
    Yapım 22: backend create_member'ı yazamadı, POST /api/members düştü; çakışma frontend'e
    gönderildi ve çözülemedi (frontend sözleşmeye uyuyordu)."""
    out = []
    for key, owner, problem in findings:
        m = ENDPOINT_METHOD.match(problem) if key == 'endpoints' and owner == 'frontend' else None
        if m and _route(m.group(1), m.group(2)) in contract:
            owner = 'backend'
        out.append((key, owner, problem))
    return out


def _blame_backend_for_missing_resources(findings, tables, backend=frozenset()):
    """Frontend şemadaki bir tablonun adresini çağırıyor ama backend'de o kaynak hiç yoksa
    eksik olan backend'dir (ör. kütüphane: frontend /api/members çağırıyor, backend yalnızca
    books yazmış). Frontend'i 'olmayan adresi çağırma' diye düzeltmek uygulamayı küçültür.
    Kaynak backend'de varsa (/api/books varken frontend /api/book çağırıyor) hata frontend'de."""
    out = []
    for key, owner, problem in findings:
        m = ENDPOINT_CALL.match(problem) if key == 'endpoints' and owner == 'frontend' else None
        if m and tables:
            res = _resource(m.group(1))
            if res in tables and res not in backend:
                owner = 'backend'
        out.append((key, owner, problem))
    return out


def _requeue(conn, row, problems):
    """Reuse the pipeline step, but use a fresh wire ID so late results cannot win."""
    task_row, category, description, route_id, agent_id, raw, agent_name = row
    payload = json.loads(raw)
    new_id = str(uuid.uuid4())
    payload['task_id'] = new_id
    # Ekip modu: düzeltme, ilk kodu yazan bilgisayara (ya da en az onun kadar iyi modele) gider
    payload['context'] = {**(payload.get('context') or {}), 'previous_agent': agent_name}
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
    findings = _blame_backend_for_missing_resources(findings, _schema_tables(conn, req),
                                                    _backend_resources(conn, req))
    findings = _blame_backend_for_contract_endpoints(findings, _contract_routes(conn, req))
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
    # A backend revision can invalidate the tests (they import the backend). The frontend is
    # regenerated only for its own problems: when the backend just adds the endpoints the
    # frontend already calls, rewriting a working (reviewed) frontend only adds risk.
    if 'backend' in grouped and 'testing' in by_category:
        grouped.setdefault('testing', ['Backend was revised; regenerate against the updated backend contract.'])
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
