"""Prepare persistent local data, then serve the game over HTTP."""
from argparse import SUPPRESS
import getpass
import sys
import warnings

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.handlers.wsgi import WSGIHandler
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from waitress import serve

from config.local import DEFAULT_GAME_ADDRESS, parse_game_address
from game.management.master import configure_master


MAX_REQUEST_BODY_SIZE = 64 * 1024**2


class Command(BaseCommand):
    help = f'Подготовить и запустить игру по HTTP (по умолчанию {DEFAULT_GAME_ADDRESS}).'

    def add_arguments(self, parser):
        parser.add_argument('addrport', nargs='?', metavar='IPv4:порт',
                            help='Адрес компьютера в локальной сети и порт. Перекрывает GAME_ADDRESS.')
        parser.add_argument(
            '--noinput', '--no-input', action='store_false', dest='interactive',
            help='Взять начальный пароль из MASTER_PASSWORD без запроса в терминале.',
        )
        parser.add_argument('--noreload', action='store_true', help=SUPPRESS)

    def handle(self, *args, **options):
        try:
            host, port = parse_game_address(options['addrport'] or settings.GAME_ADDRESS)
        except ValueError:
            raise CommandError('Укажите локальный IPv4 и порт от 1 до 65535, например 192.168.1.50:8000.') from None

        settings.DEBUG = False
        if host not in settings.ALLOWED_HOSTS:
            settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, host]
        settings.PUBLIC_BASE_URL = f'http://{host}:{port}'

        common = {'stdout': self.stdout, 'stderr': self.stderr, 'verbosity': options['verbosity']}
        call_command('migrate', interactive=False, **common)
        password = settings.MASTER_PASSWORD
        if password:
            configure_master(password)
        elif not get_user_model().objects.filter(username='master').exists():
            if not options['interactive'] or not sys.stdin.isatty():
                raise CommandError('Для первого запуска задайте MASTER_PASSWORD или запустите команду в терминале без --noinput.')
            configure_master(self.prompt_password())
        call_command('collectstatic', interactive=False, **common)

        self.stdout.write(f'Адрес игры: {settings.PUBLIC_BASE_URL}')
        try:
            serve(WSGIHandler(), host=host, port=port, max_request_body_size=MAX_REQUEST_BODY_SIZE)
        except OSError as error:
            raise CommandError(f'Не удалось запустить игру по адресу {host}:{port}. '
                               'Проверьте IP компьютера и доступность порта.') from error

    @staticmethod
    def prompt_password():
        try:
            # Never allow getpass to fall back to an echoed password.
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                password = getpass.getpass('Пароль мастера: ')
                confirmation = getpass.getpass('Повторите пароль мастера: ')
        except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
            raise CommandError('Ввод пароля недоступен или отменён. Задайте MASTER_PASSWORD.') from None
        if not password:
            raise CommandError('Пароль не может быть пустым.')
        if password != confirmation:
            raise CommandError('Пароль и его подтверждение не совпадают.')
        return password
