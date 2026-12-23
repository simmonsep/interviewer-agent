#!/usr/bin/env python3
"""One-command local development stack: API, web and workers with prefixed logs.

Standard library only, so it runs the same on Windows, macOS and Linux:

    python scripts/dev-up.py                 # API + web + prep + interview (scripted)
    python scripts/dev-up.py --all-workers   # plus career, materials and research
    python scripts/dev-up.py --provider live # real model mode (the banner warns)
    python scripts/dev-up.py --dry-run       # print the process list, start nothing

Ctrl+C (or SIGTERM) stops every child; if a child exits the whole stack stops.
This is a developer convenience only: the existing bootstrap/provision entries are
unchanged and remain the supported setup path.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The local development configs the stack cannot start without.
REQUIRED_CONFIGS = ('.private/postgres/app.json', '.private/redis/worker.json')
PROVIDERS = ('scripted', 'live')
API_PORT = '3100'


@dataclass(frozen=True)
class Process:
    name: str
    command: list[str]


def missing_configs(root=ROOT):
    return [name for name in REQUIRED_CONFIGS if not (Path(root) / name).is_file()]


def initialization_hint(missing):
    return [f'[dev-up] 缺少本机开发配置：{", ".join(missing)}',
            '[dev-up] 先初始化：docker compose up -d，然后参考 .private/postgres/bootstrap.json '
            '填写 app.json 与 .private/redis/worker.json（不要提交任何真实密钥）。']


def pnpm_command():
    found = shutil.which('pnpm') or 'pnpm'
    if os.name == 'nt' and str(found).lower().endswith(('.cmd', '.bat')):
        return ['cmd', '/c', str(found)]
    return [str(found)]


def build_plan(*, provider='scripted', all_workers=False, web=True, root=ROOT,
               python=None, pnpm=None, credentials=None):
    root = Path(root)
    python = python or sys.executable
    pnpm = pnpm or pnpm_command()
    api_config = str(root / '.private/postgres/app.json')
    worker_config = str(root / '.private/redis/worker.json')
    plan = [Process('api', [python, '-m', 'interview_agent.api', '--config', api_config,
                            '--port', API_PORT])]
    if web:
        plan.append(Process('web', [*pnpm, '--dir', 'apps/web', 'dev']))
    live_credentials = ['--credentials', credentials] if provider == 'live' and credentials else []
    plan.append(Process('prep', [python, '-m', 'interview_agent.interview_prep.worker',
                                 '--config', worker_config, '--provider', provider,
                                 *live_credentials]))
    plan.append(Process('interview', [python, '-m', 'interview_agent.interviews.worker',
                                      '--config', worker_config, '--provider', provider,
                                      *live_credentials]))
    if all_workers:
        for name, module in (('career', 'interview_agent.career.worker'),
                             ('materials', 'interview_agent.materials.worker'),
                             ('research', 'interview_agent.career.research_worker')):
            plan.append(Process(name, [python, '-m', module, '--config', worker_config,
                                       '--provider', provider, *live_credentials]))
    return plan


def banner(provider, plan):
    mode = ('live · 真实模型，会产生费用' if provider == 'live'
            else 'scripted · 不调用付费模型')
    lines = ['=' * 68,
             f' interview workbench · 本地开发栈（{mode}）',
             f' API   http://127.0.0.1:{API_PORT}',
             (' Web   http://127.0.0.1:5174' if any(p.name == 'web' for p in plan)
              else ' Web   （--no-web 已跳过）'),
             f' 进程  {", ".join(p.name for p in plan)}',
             ' 停止  Ctrl+C',
             '=' * 68]
    return '\n'.join(lines)


def _popen(process, root):
    kwargs = {'cwd': str(root), 'stdout': subprocess.PIPE, 'stderr': subprocess.STDOUT,
              'text': True, 'bufsize': 1, 'encoding': 'utf-8', 'errors': 'replace'}
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    else:
        kwargs['start_new_session'] = True
    return subprocess.Popen(process.command, **kwargs)


def _terminate(children):
    for child in children.values():
        if child.poll() is not None:
            continue
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(child.pid)],
                               capture_output=True, check=False)
            else:
                os.killpg(os.getpgid(child.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                child.terminate()
            except OSError:
                pass
    deadline = time.monotonic() + 5
    for child in children.values():
        while child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if child.poll() is None:
            try:
                if os.name == 'nt':
                    child.kill()
                else:
                    os.killpg(os.getpgid(child.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass


def supervise(plan, *, root=ROOT):
    children = {}
    stop = threading.Event()
    reason = {'code': 0}

    def handler(signum, frame):
        reason['code'] = 0
        stop.set()

    previous = {sig: signal.signal(sig, handler) for sig in (signal.SIGINT, signal.SIGTERM)}

    def pump(name, child):
        for line in child.stdout or ():
            print(f'[{name}] {line.rstrip()}', flush=True)

    try:
        for process in plan:
            child = _popen(process, root)
            children[process.name] = child
            threading.Thread(target=pump, args=(process.name, child), daemon=True).start()
        while not stop.is_set():
            for name, child in children.items():
                code = child.poll()
                if code is not None:
                    print(f'[dev-up] {name} 已退出（exit {code}），正在停止其余进程。', flush=True)
                    reason['code'] = 0 if code == 0 else 1
                    stop.set()
                    break
            time.sleep(0.2)
    finally:
        _terminate(children)
        for sig, value in previous.items():
            signal.signal(sig, value)
    return reason['code']


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--provider', choices=PROVIDERS, default='scripted',
                        help='scripted (default, no paid model) or live (real model, costs money)')
    parser.add_argument('--all-workers', action='store_true',
                        help='also start career, materials and research workers')
    parser.add_argument('--no-web', action='store_true', help='do not start the Vite dev server')
    parser.add_argument('--dry-run', action='store_true', help='print the process list and exit')
    parser.add_argument('--credentials', default=os.environ.get('INTERVIEW_DEV_CREDENTIALS'),
                        help="'vault' or a key file, only used with --provider live")
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    missing = missing_configs(args.root)
    if missing:
        for line in initialization_hint(missing):
            print(line, file=sys.stderr)
        return 2
    plan = build_plan(provider=args.provider, all_workers=args.all_workers,
                      web=not args.no_web, root=args.root, credentials=args.credentials)
    if args.dry_run:
        for process in plan:
            print(f'[dry-run] {process.name}: {" ".join(process.command)}')
        return 0
    print(banner(args.provider, plan), flush=True)
    return supervise(plan, root=args.root)


if __name__ == '__main__':
    raise SystemExit(main())
