"""Exercise the merged deployment model without contacting a Docker daemon."""
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest

from app.config import Settings


ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not shutil.which('docker'), reason='Docker Compose CLI required')


def render(directory, secrets):
    for file in ('docker-compose.yml', 'compose.selfhost.yml'):
        shutil.copyfile(ROOT / file, directory / file)
    (directory / '.env').write_text('UNRELATED_LOCAL_CREDENTIAL=sentinel\n', encoding='utf-8')
    (directory / 'private.env').write_text(
        'SECURITY_AUTH_ENABLED=false\nFRONTEND_PORT=9999\nPOSTGRES_PORT=9998\n' + secrets,
        encoding='utf-8',
    )
    return subprocess.run(
        ['docker', 'compose', '-p', 'adrs-selfhost', '--env-file', 'private.env',
         '-f', 'docker-compose.yml', '-f', 'compose.selfhost.yml', 'config', '--format', 'json'],
        cwd=directory, capture_output=True, text=True, encoding='utf-8', timeout=30,
    )


def test_private_stack_exposes_only_loopback_ui_with_shared_index_and_production_auth(tmp_path, monkeypatch):
    for name in ('ADRS_WEB_PORT', 'ADRS_PUBLIC_HOST', 'ADRS_PUBLIC_ORIGIN', 'ADRS_DB_PASSWORD',
                 'LLM_PROVIDER', 'LLM_FALLBACK_PROVIDER', 'LLM_API_KEY', 'LLM_FALLBACK_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    result = render(tmp_path, 'ADRS_DB_PASSWORD=demoPassword\nSECURITY_ENCRYPTION_KEY=demoPrivateKey\n')
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)['services']
    exposed = [(name, p.get('host_ip'), str(p['published']), p['target'])
               for name, service in services.items() for p in service.get('ports', [])]
    assert exposed == [('frontend', '127.0.0.1', '18080', 80)]
    assert not any(service.get('container_name') for service in services.values())
    db = services['db']['environment']
    assert db['POSTGRES_PASSWORD'] == 'demoPassword'
    caches = []
    for service_name in ('api', 'research-worker'):
        service = services[service_name]
        # Compose omits unresolved pass-through keys at container startup.
        env = {key: value for key, value in service['environment'].items() if value is not None}
        assert 'UNRELATED_LOCAL_CREDENTIAL' not in env
        url = urlsplit(env['DATABASE_URL'])
        assert (url.hostname, url.username, url.password, url.path) == (
            'db', db['POSTGRES_USER'], db['POSTGRES_PASSWORD'], '/' + db['POSTGRES_DB'],
        )
        with patch.dict('os.environ', env, clear=True):
            config = Settings()
            config.validate_startup_security()
            security, api = config.security, config.api
            assert security.environment == 'production'
            assert security.auth_enabled and security.secure_cookies and not security.registration_enabled
            assert api.cors_origins == ['http://localhost:18080']
        caches.extend(v['source'] for v in service['volumes']
                      if v['type'] == 'volume' and env['ADRS_CRAWL_CACHE_PATH'].startswith(v['target'] + '/'))
    assert len(caches) == 2 and caches[0] == caches[1]


def test_private_stack_refuses_missing_secrets(tmp_path, monkeypatch):
    monkeypatch.delenv('ADRS_DB_PASSWORD', raising=False)
    monkeypatch.delenv('SECURITY_ENCRYPTION_KEY', raising=False)
    assert render(tmp_path, '').returncode != 0


def test_external_https_origin_does_not_republish_backend_ports(tmp_path, monkeypatch):
    for name in ('ADRS_PUBLIC_HOST', 'ADRS_PUBLIC_ORIGIN', 'LLM_FALLBACK_PROVIDER'):
        monkeypatch.delenv(name, raising=False)
    result = render(tmp_path, 'ADRS_DB_PASSWORD=demoPassword\nSECURITY_ENCRYPTION_KEY=demoPrivateKey\n'
                    'ADRS_PUBLIC_HOST=research.example.org\nADRS_PUBLIC_ORIGIN=https://research.example.org\n'
                    'LLM_FALLBACK_PROVIDER=openai\n')
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)['services']
    assert services['frontend']['ports'][0]['host_ip'] == '127.0.0.1'
    for name in ('api', 'research-worker'):
        assert not services[name].get('ports')
        env = services[name]['environment']
        assert json.loads(env['API_CORS_ORIGINS']) == ['https://research.example.org']
        assert 'research.example.org' in json.loads(env['API_TRUSTED_HOSTS'])
        assert env['LLM_FALLBACK_PROVIDER'] == 'openai'


def test_private_stack_can_route_search_to_its_own_public_index(tmp_path, monkeypatch):
    from app.wide_web_crawler import available_search_engines

    monkeypatch.delenv("SEARXNG_URL", raising=False)
    endpoint = "https://lookup.example.org"
    rendered = render(tmp_path, "ADRS_DB_PASSWORD=test\nSECURITY_ENCRYPTION_KEY=localTestKey\n"
                      f"SEARXNG_URL={endpoint}\n")
    assert rendered.returncode == 0
    services = json.loads(rendered.stdout)["services"]
    for service in ("api", "research-worker"):
        env = {key: value for key, value in services[service]["environment"].items() if value is not None}
        with patch.dict("os.environ", env, clear=True):
            assert "searxng" in available_search_engines()
            assert services[service]["environment"]["SEARXNG_URL"] == endpoint
    assert "SEARXNG_URL" not in services["frontend"].get("environment", {})
