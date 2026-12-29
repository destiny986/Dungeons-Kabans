"""Configuration for a Windows host on a private IPv4 network."""
import os
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key


PRIVATE_NETWORKS = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
DEFAULT_GAME_ADDRESS = '192.168.1.121:8000'
SECRET_FILENAME = '.django-secret-key'
LEGACY_DEFAULT_SECRET = 'local-development-only-change-before-deploy'


def parse_game_address(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(':')
    ip = IPv4Address('127.0.0.1' if host == 'localhost' else host)
    if not (ip.is_loopback or any(ip in network for network in PRIVATE_NETWORKS)):
        raise ValueError('Address is outside the private IPv4 ranges')
    if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
        raise ValueError('Invalid port')
    return str(ip), int(port)


def local_secret_key(data_dir: Path) -> str:
    configured = os.environ.get('DJANGO_SECRET_KEY')
    if configured and configured != LEGACY_DEFAULT_SECRET:
        return configured
    path = data_dir / SECRET_FILENAME
    try:
        if not path.exists():
            # Publish the complete file without replacing a key created by another process.
            pending = NamedTemporaryFile(mode='w', encoding='ascii', dir=data_dir,
                                         prefix=f'{SECRET_FILENAME}.', delete=False)
            pending_path = Path(pending.name)
            try:
                with pending:
                    pending.write(get_random_secret_key() + '\n')
                try:
                    os.link(pending_path, path)
                except FileExistsError:
                    pass
            finally:
                pending_path.unlink(missing_ok=True)
        key = path.read_text(encoding='ascii').strip()
    except (OSError, UnicodeError) as error:
        raise ImproperlyConfigured('Не удалось прочитать или сохранить ключ Django. Проверьте DATA_DIR '
                                   'и поддержку жёстких ссылок или задайте DJANGO_SECRET_KEY.') from error
    if not key:
        raise ImproperlyConfigured('Файл ключа Django пуст. Восстановите его или задайте DJANGO_SECRET_KEY.')
    return key
