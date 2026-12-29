"""v1.0-3B: the production container configs stay minimal, private and coherent."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


def test_dockerignore_excludes_private_and_generated_paths():
    lines = read('.dockerignore').splitlines()
    entries = {line.strip() for line in lines if line.strip() and not line.startswith('#')}
    for pattern in ('.git', '.private', '.env', '.env.*', '.venv', '.bootstrap', '.uv-cache',
                    '**/node_modules', '**/__pycache__', 'browser-out-*', 'verify/',
                    'docs/records/', 'fixtures/private/'):
        assert pattern in entries, pattern
    # The public template stays available.
    assert '!.env.example' in entries


def test_dockerfile_is_multistage_non_root_and_has_a_healthcheck():
    text = read('Dockerfile')
    stages = re.findall(r'^FROM\s+(\S+)', text, re.MULTILINE)
    assert len(stages) >= 2, stages
    assert stages[0].startswith('node:24')
    assert stages[-1].startswith('python:3.13')
    assert re.search(r'^USER\s+appuser\s*$', text, re.MULTILINE)
    assert 'HEALTHCHECK' in text and 'http://127.0.0.1:3100/health' in text
    # The web build is produced in stage 1 and copied into the runtime stage.
    assert 'pnpm build' in text
    assert re.search(r'COPY --from=web \S+ /app/web-dist', text)
    # No secret is baked into the image.
    assert not re.search(r'(sk-[0-9a-f]{32}|AKIA[0-9A-Z]{16})', text)


def test_compose_prod_keeps_datastores_private_and_lists_the_core_services():
    text = read('docker-compose.prod.yml')
    services = dict(re.findall(r'^  ([a-z-]+):\n((?:    .*\n|\n)+)', text, re.MULTILINE))
    for name in ('postgres', 'redis'):
        assert name in services, name
        assert 'ports:' not in services[name], f'{name} must not publish a port'
        assert 'healthcheck:' in services[name]
    for name in ('migrate', 'api', 'worker-prep', 'worker-interview', 'proxy'):
        assert name in services, name
    assert 'profiles: ["full"]' in text
    # Passwords come from the environment, never from the file.
    assert re.search(r'\$\{POSTGRES_PASSWORD', text)
    assert re.search(r'\$\{REDIS_PASSWORD', text)
    assert not re.search(r'(password|passwd)\s*:\s*[A-Za-z0-9]{8,}', text, re.IGNORECASE)


def test_the_proxy_disables_buffering_and_bounds_the_body():
    text = read('deploy/nginx.conf.example')
    assert 'proxy_buffering off' in text
    assert 'proxy_cache off' in text
    assert re.search(r'proxy_read_timeout\s+300s', text)
    assert re.search(r'client_max_body_size\s+5m', text)
    assert 'proxy_pass http://interview_api' in text
    assert 'add_header X-Content-Type-Options nosniff always' in text


def test_the_env_example_has_placeholders_not_secrets():
    text = read('deploy/.env.prod.example')
    for key in ('POSTGRES_PASSWORD', 'REDIS_PASSWORD', 'MODEL_PROVIDER',
                'INTERVIEW_AGENT_OTLP_ENDPOINT'):
        assert re.search(rf'^{key}=', text, re.MULTILINE), key
    assert not re.search(r'(sk-[0-9a-f]{32}|AKIA[0-9A-Z]{16}|-----BEGIN)', text)
    assert 'change-me' in text
