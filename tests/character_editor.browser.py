"""Character editor integration checks in Chrome, using an isolated SQLite database.

Run: .venv/Scripts/python tests/character_editor.browser.py
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import threading
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ARTIFACTS = ROOT / '.browser-artifacts' / 'character-editor'
ARTIFACTS.mkdir(parents=True, exist_ok=True)
database = tempfile.TemporaryDirectory(dir=ARTIFACTS)
os.environ.update(DATA_DIR=database.name, MEDIA_ROOT=str(Path(database.name) / 'media'),
                  IMPORT_ROOT=str(Path(database.name) / 'imports'), DJANGO_DEBUG='true',
                  DJANGO_SETTINGS_MODULE='config.settings')

import django
django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from django.test import Client
from django.urls import reverse
from game.access import issue_invitation
from game.forms import CharacterForm
from game.media import store_png
from game.models import Action, Character, CharacterAction, InventoryEntry, Item
from game.test_forms import character_data
from game.test_media import png
from playwright.sync_api import expect, sync_playwright

settings.ALLOWED_HOSTS = ['127.0.0.1', 'testserver']
settings.STORAGES['staticfiles'] = {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}
call_command('migrate', verbosity=0)
get_user_model().objects.create_user(username='master', password='browser-only')
client = Client()
assert client.post(reverse('game:master_login'), {'password': 'browser-only'}).status_code == 302
asset = store_png(png(), size=512)
hero = CharacterForm(character_data(name='Проверочный герой')).save()
hero.portrait = asset
hero.save()
actions = [Action.objects.create(name=name, description='Подробное описание', icon=asset,
                                activation=activation, resource=resource, slot_level=level, tags=tags)
           for name, activation, resource, level, tags in [
               ('Второе дыхание', 'bonus', 'none', None, ['Общее']),
               ('Огненный шар', 'action', 'spell_slot', 3, []),
               ('Ответный удар', 'reaction', 'none', None, []),
               ('Друидическое перевоплощение', 'action', 'wildshape', None, ['Общее']),
           ]]
items = [Item.objects.create(name=name, description='Подробное описание', icon=asset, tags=tags)
         for name, tags in [('Длинный меч', ['Общее']), ('Зелье лечения', []),
                            ('Верёвка, 15 метров', []), ('Набор путешественника', [])]]
CharacterAction.objects.create(character=hero, action=actions[0])
InventoryEntry.objects.create(character=hero, item=items[0], quantity=2)
token, _ = issue_invitation(hero)
client.get(reverse('game:join', args=[token]))
replacement = ARTIFACTS / 'portrait.png'
replacement.write_bytes(png().read())
second_replacement = ARTIFACTS / 'portrait-second.png'
second_replacement.write_bytes(png(color='blue').read())


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


def check_and_restore_catalog_choices():
    try:
        assert list(hero.action_grants.values_list('action_id', flat=True)) == [actions[2].pk]
        assert hero.inventory.get(item=items[0]).quantity == 13
        CharacterAction.objects.filter(character=hero).delete()
        CharacterAction.objects.create(character=hero, action=actions[0])
        InventoryEntry.objects.filter(character=hero).update(quantity=2)
    finally:
        connections.close_all()


server = make_server('127.0.0.1', 0, get_wsgi_application(), handler_class=QuietHandler)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
base = f'http://127.0.0.1:{server.server_port}'
errors = []
try:
    with ThreadPoolExecutor(max_workers=1) as db_worker, sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome')
        context = browser.new_context()
        context.add_cookies([{'name': name, 'value': cookie.value, 'url': base}
                            for name, cookie in client.cookies.items()])
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/static/**', lambda route: route.fulfill(
            path=str(ROOT / 'game' / urlsplit(route.request.url).path.lstrip('/'))))
        for width in (1440, 1024, 390, 320):
            page.set_viewport_size({'width': width, 'height': 1000})
            for editing in (False, True):
                path = reverse('game:character_edit', args=[hero.pk]) if editing else reverse('game:character_new')
                page.goto(base + path)
                assert page.locator('.character-editor .preview-aside').count() == 0
                assert page.locator('.character-editor .preview-full').count() == 0
                portrait = page.locator('.portrait-upload img')
                if editing:
                    expect(portrait).to_be_visible()
                    assert portrait.get_attribute('src').endswith(f'{asset.digest}/')
                else:
                    expect(portrait).to_be_hidden()
                page.evaluate('''() => {
                    window.revokedUrls = [];
                    const revoke = URL.revokeObjectURL.bind(URL);
                    URL.revokeObjectURL = url => { window.revokedUrls.push(url); revoke(url); };
                }''')
                page.locator('[name=portrait]').set_input_files(str(replacement))
                expect(portrait).to_be_visible()
                first_url = portrait.get_attribute('src')
                assert first_url.startswith('blob:')
                page.locator('[name=portrait]').set_input_files(str(second_replacement))
                assert portrait.get_attribute('src') != first_url
                assert page.evaluate('window.revokedUrls') == [first_url]
                page.locator('[name=portrait]').set_input_files([])
                if editing:
                    expect(portrait).to_be_visible()
                    assert portrait.get_attribute('src').endswith(f'{asset.digest}/')
                else:
                    expect(portrait).to_be_hidden()
                expect(page.locator('.ability-editor-heading')).to_have_text('Значение · характеристика · спасбросок')
                assert page.locator('.skill-group').count() == 5
                assert [label.removesuffix(' *').strip() for label in
                        page.locator('.skill-group').nth(2).locator('label').all_inner_texts()] == [
                    'История', 'Магия', 'Природа', 'Расследование', 'Религия']
                columns = 3 if width >= 1200 else 2 if width >= 768 else 1
                assert page.locator('#action-choices').evaluate(
                    'el => getComputedStyle(el).gridTemplateColumns.split(" ").length') == columns
                assert page.locator('.weapon-row').first.evaluate(
                    'el => getComputedStyle(el).borderTopWidth') == '0px'
                assert not page.get_by_text('Количество · 0, если нет в рюкзаке').count()
                if width < 768:
                    assert page.locator('.skill-groups').evaluate(
                        'el => getComputedStyle(el).gridTemplateColumns.split(" ").length') == 1
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(ARTIFACTS / f'{width}-{"edit" if editing else "new"}.png'), full_page=True)

            # Selection filtering must follow live controls, not the saved membership.
            selection = page.locator('#action-selection-filter')
            selection.select_option('added')
            expect(page.locator('#action-choices .choice-row:visible')).to_have_count(1)
            page.locator(f'[name="action_{actions[0].pk}"]').uncheck()
            expect(page.locator('#action-choices .choice-row:visible')).to_have_count(0)
            expect(page.locator('#action-choices .no-filter-results')).to_be_visible()
            selection.select_option('missing')
            expect(page.locator('#action-choices .choice-row:visible')).to_have_count(4)
            page.locator(f'[name="action_{actions[2].pk}"]').check()
            expect(page.locator('#action-choices .choice-row:visible')).to_have_count(3)
            selection.select_option('added')
            page.locator('#action-activation-filter').select_option('reaction')
            page.locator('#action-resource-filter').select_option('none')
            page.locator('#action-choose-filter').fill('ответный')
            expect(page.locator('#action-choices .choice-row:visible')).to_have_count(1)
            link = page.locator('#action-choices .choice-row:visible a').last
            link.click()
            expect(page.locator('#app-dialog')).to_be_visible()
            page.locator('#dialog-content').get_by_role('button', name='Закрыть', exact=True).click()
            expect(page.locator('#app-dialog')).not_to_be_visible()
            expect(selection).to_have_value('added')
            expect(page.locator(f'[name="action_{actions[2].pk}"]')).to_be_checked()

            inventory_filter = page.locator('#item-selection-filter')
            inventory_filter.select_option('equipped')
            expect(page.locator('#item-choices .choice-row:visible')).to_have_count(1)
            quantity = page.locator(f'[name="item_{items[0].pk}"]')
            quantity.fill('')
            quantity.press('Tab')
            expect(page.locator('#item-choices .choice-row:visible')).to_have_count(0)
            inventory_filter.select_option('missing')
            expect(page.locator('#item-choices .choice-row:visible')).to_have_count(4)
            quantity.fill('13')
            expect(quantity).to_be_focused()
            quantity.press('Tab')
            expect(page.locator('#item-choices .choice-row:visible')).to_have_count(3)
            inventory_filter.select_option('equipped')
            page.locator('#item-choose-filter').fill('меч')
            expect(page.locator('#item-choices .choice-row:visible')).to_have_count(1)
            # Both tagged and untagged read-only cards have a real 16px gap.
            for kind, obj in [('item', items[0]), ('item', items[1]),
                              ('action', actions[0]), ('action', actions[1])]:
                page.locator('#dialog-content').evaluate('(el) => { el.innerHTML = ""; }')
                page.evaluate('''async url => {
                    const response = await fetch(url);
                    document.querySelector('#dialog-content').innerHTML = await response.text();
                }''', reverse('game:card', args=[kind, obj.pk]) + '?preview=1')
                page.evaluate('document.querySelector("#app-dialog").showModal()')
                close = page.locator('#dialog-content').get_by_role('button', name='Закрыть', exact=True)
                assert close.evaluate('el => parseFloat(getComputedStyle(el).marginTop)') == 16
                page.screenshot(path=str(ARTIFACTS / f'{width}-{kind}-{"tags" if obj.tags else "no-tags"}.png'))
                close.click()
            expect(quantity).to_have_value('13')
            expect(inventory_filter).to_have_value('equipped')

            # Hidden selections/quantities still participate in normal form submission.
            page.locator('#action-choose-filter').fill('несовпадающий поиск')
            page.locator('#item-choose-filter').fill('несовпадающий поиск')
            with page.expect_navigation():
                page.get_by_role('button', name='Сохранить персонажа').click()
            assert page.url.endswith(reverse('game:characters'))
            db_worker.submit(check_and_restore_catalog_choices).result()
            page.goto(base + reverse('game:player', args=[hero.pk]))
            page.get_by_role('tab', name='Характеристики').click()
            expect(page.locator('#player-stats .skill-group')).to_have_count(5)
            assert page.locator('#player-stats .skill-group').nth(3).locator('dt').all_text_contents() == [
                'Внимательность\n', 'Выживание\n', 'Медицина\n', 'Проницательность\n', 'Уход за животными\n']
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(ARTIFACTS / f'{width}-player.png'), full_page=True)
        assert not errors, errors
        browser.close()
finally:
    server.shutdown()
    server.server_close()
    thread.join()
    connections.close_all()
    database.cleanup()
print('CHARACTER_EDITOR_BROWSER_OK: create/edit, portraits, filters, save, dialogs, skills at 1440/1024/390/320.')
