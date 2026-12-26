#!/usr/bin/env python3
"""Sync ZAFU-PCHospital-Doc into the existing hospital KB (changed docs only)."""
import argparse
import fcntl
import json
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

DEFAULT_STAGE = '/opt/bot-stack/hospital-rag'
DEFAULT_DATA_ROOT = '/opt/bot-stack/bot/data'
REPO_URL = 'https://github.com/ZAFU-PCHospital/ZAFU-PCHospital-Doc.git'


def log(event, **fields):
    print(json.dumps({'event': event, **fields}, ensure_ascii=False), flush=True)


def github_sync(repo, branch):
    req = urllib.request.Request(
        f'https://api.github.com/repos/ZAFU-PCHospital/ZAFU-PCHospital-Doc/commits/{branch}',
        headers={'User-Agent': 'qoder-hospital-doc-sync'},
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        commit = json.load(response)['sha']
    if (repo / 'COMMIT').exists() and (repo / 'src').is_dir():
        if (repo / 'COMMIT').read_text(encoding='utf-8').strip() == commit:
            return commit
    tmp = repo.with_name(repo.name + '.tmp')
    old = repo.with_name(repo.name + '.old')
    for path in (tmp, old):
        if path.exists():
            shutil.rmtree(path)
    tmp.mkdir(parents=True)
    archive = tmp / 'docs.tar.gz'
    url = f'https://codeload.github.com/ZAFU-PCHospital/ZAFU-PCHospital-Doc/tar.gz/{commit}'
    request = urllib.request.Request(url, headers={'User-Agent': 'qoder-hospital-doc-sync'})
    with urllib.request.urlopen(request, timeout=60) as response, open(archive, 'wb') as output:
        shutil.copyfileobj(response, output)
    with tarfile.open(archive, 'r:gz') as tar:
        tar.extractall(tmp)
    roots = [p for p in tmp.iterdir() if p.is_dir() and (p / 'src').is_dir()]
    if len(roots) != 1:
        raise RuntimeError('unexpected docs archive layout')
    roots[0].rename(old)
    (old / 'COMMIT').write_text(commit, encoding='utf-8')
    old.rename(repo)
    shutil.rmtree(tmp)
    return commit


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def wait_task(api, task_id):
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        result = api.call('/api/v1/knowledge-bases/tasks/' + quote(task_id, safe=''))
        status = result.get('status')
        if status in ('completed', 'success'):
            detail = result.get('result') or {}
            failed = detail.get('failed_count', 0)
            total = detail.get('total')
            success = detail.get('success_count')
            if failed or (total is not None and success is not None and success != total):
                raise RuntimeError('import incomplete: ' + json.dumps(detail, ensure_ascii=False)[:300])
            return result
        if status in ('failed', 'error', 'cancelled'):
            raise RuntimeError('import failed: ' + json.dumps(result, ensure_ascii=False)[:300])
        time.sleep(2)
    raise RuntimeError('import task timeout: ' + task_id)


def list_kb_docs(api, kb_id):
    items, page = [], 1
    root = '/api/v1/knowledge-bases/' + quote(kb_id, safe='')
    while True:
        result = api.call(f'{root}/documents?page={page}&page_size=1000')
        batch = result.get('items', []) if isinstance(result, dict) else []
        items.extend(batch)
        total = result.get('total', len(items)) if isinstance(result, dict) else len(items)
        if not batch or len(items) >= total:
            break
        page += 1
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', default=DEFAULT_STAGE, type=Path)
    parser.add_argument('--data-root', default=DEFAULT_DATA_ROOT, type=Path)
    parser.add_argument('--branch', default='main')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    stage = args.stage.resolve()
    docs_source = stage / 'docs-source'
    manifest_path = stage / 'DOC_MANIFEST.json'
    documents_path = stage / 'documents.json'
    kb_config_path = stage / 'KB_CONFIG.json'
    lock_path = stage / 'sync.lock'

    with open(lock_path, 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log('busy')
            return 0
        old_manifest = read_json(manifest_path, {'commit': '', 'files': []})
        old_manifest_text = manifest_path.read_text(encoding='utf-8') if manifest_path.exists() else None
        old_documents_text = documents_path.read_text(encoding='utf-8') if documents_path.exists() else None
        commit = github_sync(docs_source, args.branch)
        subprocess.run([sys.executable, str(stage / 'prepare_docs.py')], cwd=str(stage), check=True)
        new_manifest = read_json(manifest_path, {'commit': '', 'files': []})
        new_documents = read_json(documents_path, {'documents': []})
        old_sha = {x['path']: x['sha256'] for x in old_manifest.get('files', [])}
        new_sha = {x['path']: x['sha256'] for x in new_manifest.get('files', [])}
        changed = sorted(p for p, sha in new_sha.items() if old_sha.get(p) != sha)
        removed = sorted(p for p in old_sha if p not in new_sha)
        log('commit', old=old_manifest.get('commit'), new=commit, changed=changed, removed=removed)
        if not changed and not removed:
            return 0
        if args.dry_run:
            if old_manifest_text is not None:
                manifest_path.write_text(old_manifest_text, encoding='utf-8')
            if old_documents_text is not None:
                documents_path.write_text(old_documents_text, encoding='utf-8')
            return 0

        kb_config = read_json(kb_config_path, {})
        kb_id = kb_config.get('kb_id')
        if not kb_id:
            raise RuntimeError('missing KB_CONFIG.json kb_id')
        timestamp = time.strftime('%Y%m%d-%H%M%S')
        history = stage / 'sync-history' / timestamp
        history.mkdir(parents=True, exist_ok=True)
        if old_manifest_text is not None:
            (history / 'DOC_MANIFEST.json').write_text(old_manifest_text, encoding='utf-8')
        if old_documents_text is not None:
            (history / 'documents.json').write_text(old_documents_text, encoding='utf-8')
        kb_dir = args.data_root / 'knowledge_base' / kb_id
        if kb_dir.exists():
            shutil.copytree(kb_dir, history / 'kb')
        kb_db = args.data_root / 'knowledge_base' / 'kb.db'
        if kb_db.exists():
            shutil.copy2(kb_db, history / 'kb.db')

        sys.path.insert(0, str(stage))
        from admin_api import AdminAPI
        api = AdminAPI()
        existing = {}
        for doc in list_kb_docs(api, kb_id):
            name = doc.get('doc_name', '')
            if name.startswith('DOC__'):
                existing.setdefault(name, []).append(doc)
        chunks_by_name = {d['file_name']: d['chunks'] for d in new_documents.get('documents', [])}
        uploaded, deleted = [], []
        try:
            for rel in changed:
                name = 'DOC__' + rel.replace('/', '__')
                chunks = chunks_by_name.get(name)
                if not chunks:
                    raise RuntimeError('missing chunks for ' + rel)
                old_docs = existing.get(name, [])
                task = api.call(
                    '/api/v1/knowledge-bases/' + quote(kb_id, safe='') + '/documents/import',
                    {'documents': [{'file_name': name, 'chunks': chunks}], 'batch_size': 8, 'tasks_limit': 1, 'max_retries': 1},
                    timeout=60,
                )
                wait_task(api, task['task_id'])
                uploaded.append(name)
                for old in old_docs:
                    api.call('/api/v1/knowledge-bases/' + quote(kb_id, safe='') + '/documents/' + quote(old['doc_id'], safe=''), method='DELETE')
                    deleted.append(old['doc_id'])
            for rel in removed:
                name = 'DOC__' + rel.replace('/', '__')
                for old in existing.get(name, []):
                    api.call('/api/v1/knowledge-bases/' + quote(kb_id, safe='') + '/documents/' + quote(old['doc_id'], safe=''), method='DELETE')
                    deleted.append(old['doc_id'])
        except Exception:
            if old_manifest_text is not None:
                manifest_path.write_text(old_manifest_text, encoding='utf-8')
            if old_documents_text is not None:
                documents_path.write_text(old_documents_text, encoding='utf-8')
            raise
        (stage / 'LAST_SYNC.json').write_text(json.dumps({
            'commit': commit,
            'changed': changed,
            'removed': removed,
            'uploaded': uploaded,
            'deleted_doc_ids': deleted,
            'time': timestamp,
        }, ensure_ascii=False, indent=2), encoding='utf-8')
        log('synced', commit=commit, changed=len(changed), removed=len(removed), uploaded=len(uploaded), deleted=len(deleted))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        log('error', error=type(exc).__name__, message=str(exc)[:300])
        raise SystemExit(1)
