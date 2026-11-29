"""Install from this checkout and print client configuration; stdlib only."""

import argparse
import subprocess
import sys
import venv
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client', default='json', choices=[
        'json', 'codex', 'claude-code', 'claude-desktop', 'cursor', 'vscode',
        'copilot-cli', 'gemini', 'grok', 'cline', 'windsurf', 'zed',
        'continue', 'lmstudio', 'http',
    ])
    parser.add_argument('--venv', type=Path, default=Path.home() / '.venvs' / 'winsight')
    args = parser.parse_args()
    if sys.platform != 'win32' or sys.version_info < (3, 10):
        parser.error('Use Windows with Python 3.10 or newer.')
    root = Path(__file__).resolve().parents[1]
    environment = args.venv.expanduser().resolve()
    python = environment / 'Scripts' / 'python.exe'
    if environment.exists():
        if not (environment / 'pyvenv.cfg').is_file() or not python.is_file():
            parser.error(f'Refusing to reuse a directory that is not a Windows venv: {environment}')
    else:
        venv.EnvBuilder(with_pip=True).create(environment)
    server = environment / 'Scripts' / 'winsight.exe'
    if server.exists():
        # Windows denies write access to a running executable. Probe without
        # writing so pip cannot partially uninstall a live MCP installation.
        try:
            with server.open('r+b'):
                pass
        except OSError:
            parser.error('Winsight is running or its executable is not writable. '
                         'Stop its MCP connection before updating, or use --venv with a new path.')
    subprocess.run([str(python), '-m', 'pip', 'install', '-e', str(root)], check=True)
    subprocess.run([str(server), '--check'], check=True)
    subprocess.run([str(server), '--config', args.client], check=True)
    print(f'\nAgent guide: {root / "AGENTS.md"}')
    print(f'Skill: {root / "skills" / "winsight" / "SKILL.md"}')
    print('Merge the printed configuration into your client, then restart its MCP connection.')
    print('No client settings, permissions, background jobs or elevated components were changed.')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from error
