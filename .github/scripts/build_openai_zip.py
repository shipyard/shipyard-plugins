"""Build the hosted plugin's ZIP for the OpenAI (ChatGPT) plugin directory.

OpenAI's portal needs two things the other clients don't: an OAuth block on
the MCP server (`extensions.com.openai.auth` in mcp.json) and the reviewers'
test cases (`extensions.com.openai.review` in plugin.json). The Agent Plugins
1.0.0 mcp.json schema allows no extra keys on a server, and Kiro imports
hosted/ as it is, so neither lives in hosted/. They live in openai/ and are
merged in here:

- openai/auth.json   -> mcpServers.shipyard.extensions["com.openai"].auth
- openai/review.json -> extensions["com.openai"].review in plugin.json

The ZIP holds hosted/ without the Claude-only files (.claude-plugin/,
.mcp.json). Entries are sorted and dated 1980-01-01, so one commit always
builds the same bytes.

Usage: build_openai_zip.py [--out PATH]
Default PATH is dist/shipyard-hosted-openai-<version>.zip. Exits 1 with one
line per problem and writes nothing if the merged package isn't valid.
"""

import argparse
import copy
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOSTED = ROOT / 'hosted'
OVERLAY = ROOT / 'openai'
LEFT_OUT = {'.claude-plugin', '.mcp.json', '.DS_Store'}
SERVER = 'shipyard'
ISSUER = 'https://shipyard.build'
# The hosted server's tools (HostedToolScopes in shipyard-cli). A test case
# naming any other tool would send reviewers after something that isn't there.
HOSTED_TOOLS = {
    'plan_application',
    'create_application',
    'update_application',
    'get_environments',
    'get_environment',
    'get_build_history',
    'get_failure_details',
    'get_build_logs',
}
MIN_POSITIVE = 5
MIN_NEGATIVE = 3


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def check_auth(auth: dict) -> list[str]:
    problems = []
    want = {
        'type': 'oauth',
        'authorizationUrl': f'{ISSUER}/oauth/authorize',
        'tokenUrl': f'{ISSUER}/oauth/token',
    }
    for key, value in want.items():
        if auth.get(key) != value:
            problems.append(f'openai/auth.json: {key} must be {value!r}, got {auth.get(key)!r}')
    client = auth.get('client') or {}
    # ChatGPT is a public client on Shipyard: PKCE, no secret. A secret here
    # would be published in the ZIP.
    if client != {'mode': 'provided', 'clientId': 'chatgpt', 'tokenEndpointAuthMethod': 'none'}:
        problems.append(
            'openai/auth.json: client must be {"mode": "provided", "clientId": "chatgpt", '
            '"tokenEndpointAuthMethod": "none"}'
        )
    return problems


def check_review(review: dict) -> list[str]:
    problems = []
    cases = review.get('test_cases') or {}
    positive = cases.get('positive') or []
    negative = cases.get('negative') or []
    if len(positive) < MIN_POSITIVE:
        problems.append(f'openai/review.json: {len(positive)} positive test cases, the portal needs {MIN_POSITIVE}')
    if len(negative) < MIN_NEGATIVE:
        problems.append(f'openai/review.json: {len(negative)} negative test cases, the portal needs {MIN_NEGATIVE}')
    for i, case in enumerate(positive):
        where = f'openai/review.json: positive[{i}]'
        for key in ('description', 'prompt', 'tools_triggered', 'expected_behavior'):
            if not isinstance(case.get(key), str) or not case[key].strip():
                problems.append(f'{where}: {key} must be a non-empty string')
        tools = case.get('tools_triggered')
        if isinstance(tools, str):
            for tool in (t.strip() for t in tools.split(',')):
                if tool not in HOSTED_TOOLS:
                    problems.append(f'{where}: {tool!r} is not a hosted server tool')
    for i, case in enumerate(negative):
        where = f'openai/review.json: negative[{i}]'
        for key in ('description', 'prompt'):
            if not isinstance(case.get(key), str) or not case[key].strip():
                problems.append(f'{where}: {key} must be a non-empty string')
    return problems


def merged_manifests() -> tuple[dict, dict, list[str]]:
    mcp = load(HOSTED / 'mcp.json')
    plugin = load(HOSTED / 'plugin.json')
    auth = load(OVERLAY / 'auth.json')
    review = load(OVERLAY / 'review.json')
    problems = check_auth(auth) + check_review(review)

    server = (mcp.get('mcpServers') or {}).get(SERVER)
    if server is None:
        problems.append(f'hosted/mcp.json: no {SERVER!r} server')
        return mcp, plugin, problems
    if 'extensions' in server:
        problems.append('hosted/mcp.json: extensions belong in openai/auth.json, not hosted/')
    if 'review' in (plugin.get('extensions') or {}).get('com.openai', {}):
        problems.append('hosted/plugin.json: review belongs in openai/review.json, not hosted/')

    mcp = copy.deepcopy(mcp)
    plugin = copy.deepcopy(plugin)
    mcp['mcpServers'][SERVER].setdefault('extensions', {}).setdefault('com.openai', {})['auth'] = auth
    plugin.setdefault('extensions', {}).setdefault('com.openai', {})['review'] = review
    return mcp, plugin, problems


def package_files(mcp: dict, plugin: dict) -> dict[str, tuple[bytes, int]]:
    """Path in the ZIP -> (content, mode). Executable files (the skill's git script) stay executable."""
    files = {}
    for path in sorted(HOSTED.rglob('*')):
        rel = path.relative_to(HOSTED)
        if path.is_dir() or LEFT_OUT & set(rel.parts):
            continue
        files[rel.as_posix()] = (path.read_bytes(), 0o755 if path.stat().st_mode & 0o111 else 0o644)
    files['mcp.json'] = ((json.dumps(mcp, indent=2) + '\n').encode(), 0o644)
    files['plugin.json'] = ((json.dumps(plugin, indent=2) + '\n').encode(), 0o644)
    return files


def zip_bytes(files: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            content, mode = files[name]
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, content)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', type=Path, help='where to write the ZIP')
    args = parser.parse_args()

    mcp, plugin, problems = merged_manifests()
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1

    out = args.out or ROOT / 'dist' / f'shipyard-hosted-openai-{plugin["version"]}.zip'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(zip_bytes(package_files(mcp, plugin)))
    print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
