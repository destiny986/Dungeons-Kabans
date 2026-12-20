"""Regression checks for reviewed journal controls and browser/server boundaries."""
import uuid
from html.parser import HTMLParser

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from game.models import Action, Character, CharacterGrant, ChatMessage, Event, Item, MediaAsset
from game.test_web import joined

pytestmark = pytest.mark.django_db


@pytest.fixture
def ui_master(client, settings):
    settings.STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}, 'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
    get_user_model().objects.create_user(username='master', password='secret')
    assert client.post(reverse('game:master_login'), {'password': 'secret'}).status_code == 302
    return client


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


@pytest.mark.parametrize('editing', [False, True])
def test_event_preview_keeps_full_description_out_of_compact_card(ui_master, editing):
    event = Event.objects.create(name='Туман', description='Скрытое полное описание', color='red')
    url = reverse('game:catalog_edit', args=['event', event.pk]) if editing else reverse('game:catalog_new', args=['event'])
    response = ui_master.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    compact = html.split('data-preview-card>', 1)[1].split('<h3 class="preview-label">', 1)[0]
    full = html.split('<article class="paper preview-full detail-card">', 1)[1].split('</article>', 1)[0]
    assert not any(attrs.get('data-preview') == 'description' for _, attrs in Controls(compact).elements)
    assert any(attrs.get('data-preview') == 'name' for _, attrs in Controls(compact).elements)
    assert any(attrs.get('data-preview') == 'description' for _, attrs in Controls(full).elements)
    if editing:
        assert event.description not in compact
        assert event.description in full


def test_master_event_cards_show_only_names_and_keep_search_metadata(ui_master):
    event = Event.objects.create(name='Появление кабана', description='Секретное описание', color='blue', tags=['Лес'])
    for url in ('game:master', 'game:master_poll'):
        response = ui_master.get(reverse(url))
        html = response.content.decode()
        card = html.split('class="event-card ', 1)[1].split('</a>', 1)[0]
        attrs, body = card.split('>', 1)
        assert event.name in body
        assert event.description not in body
        assert 'Лес' not in body
        assert event.description in attrs  # Search by full description still works.
        assert 'data-dialog' in attrs


@pytest.mark.parametrize('kind', ['event', 'item', 'action'])
def test_master_full_catalog_card_is_neutral_and_keeps_all_three_controls(ui_master, kind):
    if kind == 'event':
        event = Event.objects.create(name='Кабан', description='Описание события', color='blue', tags=['Лес'])
    else:
        asset = MediaAsset.objects.create(digest='b'*64, path='b'*64+'.png', width=64, height=64)
        model = Item if kind == 'item' else Action
        event = model.objects.create(name='Факел', description='Описание предмета', tags=['Лес'], icon=asset)
    html = ui_master.get(reverse('game:card', args=[kind, event.pk])).content.decode()
    elements = Controls(html).elements
    article = next(attrs for tag, attrs in elements if tag == 'article')
    assert 'event-blue' not in article.get('class', '').split()
    assert event.description in html and 'Лес' in html
    edit = next(attrs for tag, attrs in elements if tag == 'a' and attrs.get('href') == reverse('game:catalog_edit', args=[kind, event.pk]))
    send = next(attrs for tag, attrs in elements if tag == 'summary')
    delete = next(attrs for tag, attrs in elements if tag == 'button' and attrs.get('type') == 'submit')
    assert set(edit['class'].split()) == set(send['class'].split()) == set(delete['class'].split())
    tools = html.split('class="card-tools', 1)[1].split('</details>', 1)[0]
    assert '<summary' in tools  # Sending belongs to the same toolbar as editing.
    for operation in ('catalog_send', 'catalog_delete'):
        assert any(tag == 'form' and attrs.get('method') == 'post' and attrs.get('action') == reverse('game:' + operation, args=[kind, event.pk]) for tag, attrs in elements)


@pytest.mark.parametrize('kind', ['item', 'action'])
def test_master_icon_tooltip_has_no_native_title_in_page_or_poll(ui_master, kind):
    asset = MediaAsset.objects.create(digest='c'*64, path='c'*64+'.png', width=64, height=64)
    model = Item if kind == 'item' else Action
    item = model.objects.create(name='Шипы <железные>', description='Описание', icon=asset)
    for endpoint in ('game:master', 'game:master_poll'):
        html = ui_master.get(reverse(endpoint)).content.decode()
        icon = next(attrs for tag, attrs in Controls(html).elements
                    if tag == 'a' and attrs.get('href') == reverse('game:card', args=[kind, item.pk]))
        assert 'title' not in icon
        assert icon['aria-label'] == item.name
        assert icon['data-catalog-tooltip'] == item.name


def test_character_editor_exposes_combined_filters_and_slot_level(ui_master):
    asset = MediaAsset.objects.create(digest='a'*64, path='a'*64+'.png', width=64, height=64)
    spell = Action.objects.create(name='Седьмой круг', description='Описание', icon=asset, activation='reaction', resource='spell_slot', slot_level=7)
    html = ui_master.get(reverse('game:character_new')).content.decode()
    elements = Controls(html).elements
    filters = {attrs['data-filter-key']: attrs for tag, attrs in elements if tag == 'select' and attrs.get('data-filter') == 'action-choices'}
    assert set(filters) == {'activation', 'resource', 'selection'}
    assert any(tag == 'select' and attrs.get('data-filter') == 'item-choices'
               and attrs.get('data-filter-key') == 'selection' for tag, attrs in elements)
    options = {attrs.get('value') for tag, attrs in elements if tag == 'option'}
    assert {'action', 'bonus', 'reaction', 'free', 'none', 'rage', 'wildshape',
            'added', 'missing', 'equipped', *{f'spell_slot_{n}' for n in range(1, 8)}} <= options
    rows = [attrs for tag, attrs in elements if attrs.get('data-activation') == 'reaction']
    assert rows[0]['data-resource'] == 'spell_slot_7'
    assert '7 уровень' in html
    assert any(attrs.get('name') == f'action_{spell.pk}' for tag, attrs in elements if tag == 'input')


def test_local_editor_script_url_changes_with_source(ui_master, settings, monkeypatch, tmp_path):
    from django.contrib.staticfiles import finders

    source = tmp_path / 'app.js'
    source.write_text('old')
    monkeypatch.setattr(finders, 'find', lambda path: str(source) if path == 'game/app.js' else None)
    settings.DEBUG = True

    def script_url():
        html = ui_master.get(reverse('game:character_new')).content.decode()
        return next(attrs['src'] for tag, attrs in Controls(html).elements
                    if tag == 'script' and '/game/app.js' in attrs.get('src', ''))

    first_url = script_url()
    source.write_text('new content')
    second_url = script_url()
    assert first_url.startswith('/static/game/app.js?v=')
    assert second_url != first_url
    settings.DEBUG = False
    assert script_url() == '/static/game/app.js'


@pytest.mark.parametrize('invalid', ['-1', ''])
def test_invalid_health_uses_server_reason_and_keeps_confirmed_health(ui_master, invalid):
    hero = Character.objects.create(name='Следопыт', character_class='Друид', health_current=12, health_max=20)
    player = joined(hero)
    html = player.get(reverse('game:player', args=[hero.pk])).content.decode()
    health_form = next(attrs for tag, attrs in Controls(html).elements if tag == 'form' and 'data-health-form' in attrs)
    assert 'novalidate' in health_form  # Invalid blur must reach the reason-producing endpoint.
    response = player.post(reverse('game:health', args=[hero.pk]), {'health_current': invalid, 'request_id': uuid.uuid4()}, HTTP_HX_REQUEST='true')
    assert response.status_code == 422
    assert b'class="confirmation"' in response.content
    hero.refresh_from_db()
    assert hero.health_current == 12


def test_read_acknowledgement_does_not_advance_to_unrendered_message(ui_master):
    hero = Character.objects.create(name='Летописец', character_class='Бард')
    player = joined(hero)
    def send(text):
        assert ui_master.post(reverse('game:chat_send'), {'recipient_id': hero.pk, 'text': text, 'request_id': uuid.uuid4()}).status_code == 302
        return ChatMessage.objects.latest('id')
    rendered = send('Уже показано')
    assert 'Уже показано' in player.get(reverse('game:player', args=[hero.pk])).content.decode()
    unseen = send('Ещё не показано')
    assert player.post(reverse('game:chat_read', args=[hero.pk]), {'through_id': rendered.pk}).status_code == 302
    grant = CharacterGrant.objects.get(character=hero, session_key=player.session.session_key)
    assert grant.last_read_message_id == rendered.pk < unseen.pk
    assert player.get(reverse('game:player', args=[hero.pk])).context['unread'] == 1
