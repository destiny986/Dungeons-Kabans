"""Local startup contracts; only the blocking HTTP server is replaced."""
import io
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.migrations.recorder import MigrationRecorder

from config.local import DEFAULT_GAME_ADDRESS

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def startup(settings, tmp_path, monkeypatch):
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']
    settings.PUBLIC_BASE_URL = ''
    settings.GAME_ADDRESS = DEFAULT_GAME_ADDRESS
    settings.MASTER_PASSWORD = ''
    settings.STATIC_ROOT = tmp_path / 'static'
    server = Mock()
    monkeypatch.setattr('game.management.commands.serve_game.serve', server)
    return server


def launch(*args, **kwargs):
    output = io.StringIO()
    call_command('serve_game', *args, stdout=output, stderr=output, verbosity=0, **kwargs)
    return output.getvalue()


@pytest.mark.parametrize('args', [(), ('192.168.10.5:8765',)])
def test_lan_bind_host_and_invitation_use_one_address(startup, settings, args):
    settings.MASTER_PASSWORD = 'test-secret'
    settings.GAME_ADDRESS = '127.0.0.1:8000' if args else '192.168.10.5:8765'
    output = launch(*args, '--noinput')
    assert startup.call_args.kwargs == {'host': '192.168.10.5', 'port': 8765,
                                       'max_request_body_size': 64 * 1024**2}
    assert '192.168.10.5' in settings.ALLOWED_HOSTS and '*' not in settings.ALLOWED_HOSTS
    assert settings.PUBLIC_BASE_URL == 'http://192.168.10.5:8765'
    assert settings.PUBLIC_BASE_URL in output


def test_generated_django_secret_is_private_to_data_dir_and_survives_concurrent_starts(tmp_path):
    env = {**os.environ, 'DATA_DIR': str(tmp_path / 'data'),
           'MEDIA_ROOT': str(tmp_path / 'media'), 'IMPORT_ROOT': str(tmp_path / 'imports')}
    env.pop('DJANGO_SECRET_KEY', None)
    command = [sys.executable, '-c', 'from config.settings import SECRET_KEY; print(len(SECRET_KEY))']
    workers = [subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    try:
        for worker in workers:
            output, _ = worker.communicate(timeout=20)
            assert worker.returncode == 0
            assert int(output) >= 50
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.communicate()
    key_path = tmp_path / 'data' / '.django-secret-key'
    saved = key_path.read_text(encoding='ascii')
    subprocess.check_call([sys.executable, '-c',
                           'from config.settings import DATA_DIR, SECRET_KEY; '
                           'assert SECRET_KEY == (DATA_DIR / ".django-secret-key").read_text().strip()'], env=env)
    subprocess.check_call([sys.executable, '-c',
                           'from config.settings import SECRET_KEY; assert SECRET_KEY == "explicit-key"'],
                          env={**env, 'DJANGO_SECRET_KEY': 'explicit-key'})
    assert key_path.read_text(encoding='ascii') == saved


@pytest.mark.parametrize('static_location', ['.', 'data', 'data/media', 'data/imports/nested'])
def test_static_root_must_be_separate_from_private_files(tmp_path, static_location):
    env = {**os.environ, 'DATA_DIR': str(tmp_path / 'data'),
           'MEDIA_ROOT': str(tmp_path / 'data' / 'media'), 'IMPORT_ROOT': str(tmp_path / 'data' / 'imports'),
           'STATIC_ROOT': str(tmp_path / static_location), 'PYTHONIOENCODING': 'utf-8'}
    result = subprocess.run([sys.executable, '-c', 'import config.settings'], capture_output=True,
                            encoding='utf-8', timeout=20, check=False, env=env)
    assert result.returncode != 0
    assert 'STATIC_ROOT' in result.stderr and 'данными' in result.stderr


def test_first_start_prepares_database_static_and_master(startup, settings):
    settings.MASTER_PASSWORD = 'first-start-secret'
    output = launch('--noreload', '--noinput')
    assert get_user_model().objects.get(username='master').check_password('first-start-secret')
    assert MigrationRecorder.Migration.objects.filter(app='game').exists()
    assert (settings.STATIC_ROOT / 'staticfiles.json').exists()
    assert 'first-start-secret' not in output
    startup.assert_called_once()
    assert startup.call_args.kwargs == {'host': '192.168.1.121', 'port': 8000,
                                       'max_request_body_size': 64 * 1024**2}
    assert settings.DEBUG is False
    assert settings.PUBLIC_BASE_URL == 'http://192.168.1.121:8000'


def test_existing_master_hash_and_session_survive_without_password(startup):
    user = get_user_model().objects.create_user(username='master', password='existing-secret')
    encoded = user.password
    session = Session.objects.create(session_key='existing-session', session_data='unchanged', expire_date='2099-01-01T00:00Z')
    launch('--noinput')
    user.refresh_from_db()
    assert user.password == encoded
    assert Session.objects.get(pk=session.pk).session_data == 'unchanged'
    startup.assert_called_once()


def test_explicit_password_reuses_bootstrap_hash_semantics(startup, settings):
    settings.MASTER_PASSWORD = 'supplied-secret'
    launch('--noinput')
    user = get_user_model().objects.get(username='master')
    encoded = user.password
    launch('--noinput')
    user.refresh_from_db()
    assert user.password == encoded
    settings.MASTER_PASSWORD = 'replacement-secret'
    launch('--noinput')
    user.refresh_from_db()
    assert user.password != encoded and user.check_password('replacement-secret')


@pytest.mark.parametrize('noinput,tty', [(True, True), (False, False)])
def test_missing_password_never_prompts_noninteractively(startup, monkeypatch, noinput, tty):
    monkeypatch.setattr('sys.stdin.isatty', lambda: tty)
    prompt = Mock(side_effect=AssertionError('must not prompt'))
    monkeypatch.setattr('getpass.getpass', prompt)
    with pytest.raises(CommandError, match='MASTER_PASSWORD'):
        launch(interactive=not noinput)
    assert not get_user_model().objects.filter(username='master').exists()
    startup.assert_not_called()
    prompt.assert_not_called()


def test_first_start_prompts_privately_and_confirms(startup, monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    prompt = Mock(side_effect=['private-secret', 'private-secret'])
    monkeypatch.setattr('getpass.getpass', prompt)
    output = launch()
    assert prompt.call_count == 2
    assert get_user_model().objects.get(username='master').check_password('private-secret')
    assert 'private-secret' not in output


@pytest.mark.parametrize('answers', [('', ''), ('one-secret', 'different-secret')])
def test_blank_or_mismatched_confirmation_fails_without_master(startup, monkeypatch, answers):
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('getpass.getpass', Mock(side_effect=answers))
    with pytest.raises(CommandError, match='Пароль'):
        launch()
    assert not get_user_model().objects.filter(username='master').exists()
    startup.assert_not_called()


@pytest.mark.parametrize('address', ['0.0.0.0:8000', '8.8.8.8:8000', '192.168.10.5:0',
                                    '192.168.10.5:65536', 'http://192.168.10.5:8000'])
def test_invalid_bind_address_is_refused_before_preparation(startup, settings, address):
    settings.MASTER_PASSWORD = 'test-secret'
    with pytest.raises(CommandError, match='IPv4'):
        launch(address)
    assert not settings.STATIC_ROOT.exists()
    assert not get_user_model().objects.exists()
    startup.assert_not_called()

@pytest.mark.parametrize('error', [EOFError(), KeyboardInterrupt()])
def test_interrupted_private_input_fails_clearly_without_master(startup, monkeypatch, error):
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('getpass.getpass', Mock(side_effect=error))
    with pytest.raises(CommandError, match='Ввод пароля'):
        launch()
    assert not get_user_model().objects.filter(username='master').exists()
    startup.assert_not_called()


def test_private_input_never_falls_back_to_echo(startup, monkeypatch):
    import getpass
    import warnings

    monkeypatch.setattr('sys.stdin.isatty', lambda: True)

    def unsafe_prompt(prompt):
        warnings.warn('Cannot disable terminal echo', getpass.GetPassWarning)
        pytest.fail('password input must stop before an echoed fallback')

    monkeypatch.setattr('getpass.getpass', unsafe_prompt)
    with pytest.raises(CommandError, match='Ввод пароля'):
        launch()
    assert not get_user_model().objects.filter(username='master').exists()
    startup.assert_not_called()
