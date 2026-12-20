"""Exercise the real local HTTP server on an isolated SQLite database."""
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'Игрок проверки'
PASSWORD = 'windows-smoke-test-password'


def browser():
    return build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))


def game_url(host):
    with socket.socket() as listener:
        listener.bind((host, 0))
        return f'http://{host}:{listener.getsockname()[1]}'


def stop_game(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        # The Windows venv launcher runs Python in a child process.
        subprocess.run(['taskkill', '/pid', str(process.pid), '/t', '/f'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def running_game(url, env, log_path):
    address = url.removeprefix('http://')
    with log_path.open('w', encoding='utf-8') as log:
        process = subprocess.Popen(
            [sys.executable, 'manage.py', 'serve_game', address, '--noinput'],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            opener = browser()
            deadline = time.monotonic() + 40
            last_error = None
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with opener.open(url + '/healthz/', timeout=2) as response:
                        if json.load(response) == {'status': 'ok'}:
                            break
                except (URLError, TimeoutError) as error:
                    last_error = error
                    time.sleep(0.1)
            else:
                raise AssertionError('The local server did not become ready') from last_error
            yield
        finally:
            stop_game(process)


def create_character(env):
    code = """
import hashlib
import json
from django.conf import settings
from django.urls import reverse
from game.models import Character, MediaAsset
from PIL import Image

temp_image = settings.MEDIA_ROOT / 'portrait.png'
Image.new('RGB', (1, 1)).save(temp_image)
digest = hashlib.sha256(temp_image.read_bytes()).hexdigest()
path = digest + '.png'
temp_image.rename(settings.MEDIA_ROOT / path)
asset = MediaAsset.objects.create(digest=digest, path=path, width=1, height=1)
player = Character.objects.create(name='Игрок проверки', character_class='Маг', portrait=asset)
other = Character.objects.create(name='Другой игрок', character_class='Маг', is_active=True)
print(json.dumps({
    'invite': reverse('game:invite', args=[player.pk]),
    'player': reverse('game:player', args=[player.pk]),
    'other': reverse('game:player', args=[other.pk]),
    'portrait': reverse('game:media', args=[digest]),
}))
"""
    command = [sys.executable, 'manage.py', 'shell', '-v', '0', '-c', code]
    return json.loads(subprocess.check_output(command, cwd=ROOT, env=env, encoding='utf-8', timeout=20))


def csrf_from(page):
    return re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page)[1].decode('ascii')


def post(opener, base_url, path, csrf, **fields):
    body = urlencode({'csrfmiddlewaretoken': csrf, **fields}).encode('ascii')
    return opener.open(Request(base_url + path, data=body, headers={'Origin': base_url}), timeout=3)


def verify_gameplay(url, env):
    urls = create_character(env)
    master, player = browser(), browser()
    with master.open(url, timeout=3) as response:
        home = response.read()
    css = re.search(rb'href="(/static/game/app\.[a-f0-9]+\.css)"', home)[1].decode('ascii')
    with master.open(url + css, timeout=3) as response:
        assert response.headers.get_content_type() == 'text/css' and response.read()
    with post(master, url, '/master/login/', csrf_from(home), password=PASSWORD) as response:
        assert response.geturl().endswith('/master/')
        master_csrf = csrf_from(response.read())
    with post(master, url, urls['invite'], master_csrf) as response:
        invitation = response.read()
    assert b'data:image/png;base64,' in invitation
    invitation_url = re.search(rb'id="invitation-link" value="([^"]+)"', invitation)[1].decode('ascii')
    assert invitation_url.startswith(url + '/join/')

    try:
        player.open(url + urls['portrait'], timeout=3).close()
    except HTTPError as error:
        assert error.code == 404
        error.close()
    else:
        raise AssertionError('The portrait is publicly readable')
    with player.open(invitation_url, timeout=3) as response:
        assert response.geturl() == url + urls['player']
        assert PROFILE.encode() in response.read()
    with player.open(url + urls['portrait'], timeout=3) as response:
        assert response.read().startswith(b'\x89PNG\r\n\x1a\n')
    with player.open(url + urls['other'], timeout=3) as response:
        assert response.geturl() == url + '/'
    return player, urls['player'], invitation_url


def smoke(host='127.0.0.1'):
    scratch = ROOT / 'data'
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='lan-smoke-', dir=scratch) as root:
        root = Path(root)
        env = {**os.environ, 'DATA_DIR': str(root / 'data'), 'MEDIA_ROOT': str(root / 'media'),
               'IMPORT_ROOT': str(root / 'imports'), 'STATIC_ROOT': str(root / 'static'),
               'PYTHONIOENCODING': 'utf-8', 'MASTER_PASSWORD': PASSWORD, 'DJANGO_DEBUG': 'true'}
        env.pop('DJANGO_SECRET_KEY', None)
        url = game_url(host)
        log_path = root / 'server.log'
        try:
            with running_game(url, env, log_path):
                player, player_path, invitation = verify_gameplay(url, env)
            env.pop('MASTER_PASSWORD')
            with running_game(url, env, log_path):
                with player.open(url + player_path, timeout=3) as response:
                    assert response.geturl() == url + player_path
                with browser().open(invitation, timeout=3) as response:
                    assert response.geturl() == url + player_path
        except Exception:
            if log_path.is_file():
                print(log_path.read_text(encoding='utf-8'), file=sys.stderr)
            raise
    print('Local HTTP startup, static files, master login, invitations, access and restart passed.')


if __name__ == '__main__':
    smoke(*sys.argv[1:])
