"""Short atomic mutations, durable browser-scoped idempotency."""
import hashlib
import json
import re
import uuid
from copy import deepcopy
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.core.validators import MaxValueValidator
from django.db import transaction
from django.db.models import F, Max

from .access import get_character_grant, has_master_access
from .chat import create_message
from . import undo as undo_history
from .validators import normalize_name
from .models import (Action, Character, CharacterAction, CharacterGrant, CharacterResource,
                     ChatMessage, Event, InventoryEntry, Item, Operation, UndoEntry)


class DomainError(Exception):
    def __init__(self, message, status='error'):
        self.result = {'status': status, 'message': message}


def _service(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            with transaction.atomic():
                return function(*args, **kwargs)
        except DomainError as exc:
            return exc.result
    return wrapped


def _uuid(value):
    if not isinstance(value, (str, uuid.UUID)):
        raise DomainError('Некорректный идентификатор.')
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise DomainError('Некорректный идентификатор.') from None


def _integer(value, minimum=0, maximum=None):
    if isinstance(value, str):
        if not re.fullmatch(r'[0-9]+', value) or len(value) > 100:
            raise DomainError('Введите целое неотрицательное число.')
        value = int(value)
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise DomainError('Число вне допустимого диапазона.')
    return value


def _maximum(model, field):
    return min(v.limit_value for v in model._meta.get_field(field).validators
               if isinstance(v, MaxValueValidator))


def _player(request, character_id):
    character_id = _uuid(character_id)
    grant = get_character_grant(request, character_id)
    if grant is None:
        raise PermissionDenied
    return grant


def _master(request):
    if not has_master_access(request):
        raise PermissionDenied
    return 'master:' + request.session.session_key


def _begin(scope, request_id, intent):
    key = _uuid(request_id)
    fingerprint = hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    old = Operation.objects.filter(scope=scope, key=key).first()
    if old and old.fingerprint != fingerprint:
        raise DomainError('Этот идентификатор запроса уже использован для другого действия.')
    return key, fingerprint, old.result if old else None


def _complete(scope, key, fingerprint, *, undo=None, **extra):
    result = {'status': 'ok', 'message': 'Готово.', **extra}
    operation = Operation.objects.create(scope=scope, key=key, fingerprint=fingerprint, result=result)
    if undo is not None:
        undo_history.record(operation, **undo)
    return result


@_service
def copy_character(request, character_id, request_id):
    scope = _master(request)
    character_id = _uuid(character_id)
    key, fingerprint, replay = _begin(scope, request_id,
        {'kind': 'copy_character', 'character': str(character_id)})
    if replay is not None:
        return replay
    source = Character.objects.filter(pk=character_id).first()
    if source is None:
        raise DomainError('Персонаж уже удалён. Обновите список.', 'stale')

    base = re.sub(r'(?: копия \([1-9][0-9]*\))+$', '', source.name, flags=re.IGNORECASE)
    occupied = set(Character.objects.values_list('normalized_name', flat=True))
    limit = Character._meta.get_field('name').max_length
    number = 1
    while True:
        suffix = f' копия ({number})'
        name = base[:limit - len(suffix)].rstrip() + suffix
        if normalize_name(name) not in occupied:
            break
        number += 1

    # Explicit sheet fields keep access state and future service metadata out of copies.
    sheet_fields = ('character_class', 'portrait_id', 'backstory', 'traits',
        'abilities', 'saves', 'skills', 'weapons', 'health_current', 'health_max',
        'speed', 'armor_class', 'proficiency_bonus', 'can_cast', 'can_rage',
        'can_wildshape', 'spellcasting_ability', 'spell_save_dc', 'spell_attack_bonus')
    clone = Character.objects.create(name=name,
        **{field: deepcopy(getattr(source, field)) for field in sheet_fields})
    CharacterResource.objects.bulk_create([
        CharacterResource(character=clone, kind=row.kind, level=row.level,
                          maximum=row.maximum)
        for row in source.resources.all()])
    InventoryEntry.objects.bulk_create([
        InventoryEntry(character=clone, item_id=row.item_id, quantity=row.quantity)
        for row in source.inventory.all()])
    CharacterAction.objects.bulk_create([
        CharacterAction(character=clone, action_id=row.action_id)
        for row in source.action_grants.all()])
    return _complete(scope, key, fingerprint, character_id=str(clone.pk))


def _bump(character):
    if character.revision >= _maximum(Character, 'revision'):
        raise DomainError('Достигнут предел версии персонажа.')
    Character.objects.filter(pk=character.pk).update(revision=F('revision') + 1)
    character.refresh_from_db()


@_service
def set_health(request, character_id, value, request_id):
    grant = _player(request, character_id)
    value = _integer(value, maximum=_maximum(Character, 'health_current'))
    scope = 'player:' + str(grant.pk)
    key, fingerprint, replay = _begin(scope, request_id,
        {'kind': 'health', 'character': str(grant.character_id), 'value': value})
    if replay is not None:
        return replay
    old = grant.character.health_current
    if value != old:
        Character.objects.filter(pk=grant.character_id).update(health_current=value)
        _bump(grant.character)
        create_message(recipients=[grant.character_id], kind='health', from_master=False,
            sender_character_id=grant.character_id, text='Изменено здоровье.', metadata={'old': old, 'new': value})
    return _complete(scope, key, fingerprint)


@_service
def remove_item(request, character_id, item_id, quantity, request_id):
    grant = _player(request, character_id)
    item_id = _uuid(item_id)
    quantity = _integer(quantity, 1, _maximum(InventoryEntry, 'quantity'))
    scope = 'player:' + str(grant.pk)
    key, fingerprint, replay = _begin(scope, request_id,
        {'kind': 'remove_item', 'character': str(grant.character_id), 'item': str(item_id), 'quantity': quantity})
    if replay is not None:
        return replay
    entry = InventoryEntry.objects.filter(character_id=grant.character_id, item_id=item_id).first()
    if entry is None or entry.quantity < quantity:
        raise DomainError('Недостаточно предметов.')
    before = entry.quantity
    if entry.quantity == quantity:
        entry.delete()
    else:
        InventoryEntry.objects.filter(pk=entry.pk, quantity__gte=quantity).update(quantity=F('quantity') - quantity)
    _bump(grant.character)
    message = create_message(recipients=[grant.character_id], kind='item_remove',
        sender_character_id=grant.character_id, item_id=item_id, from_master=False,
        text='Удалён предмет из инвентаря.', metadata={'quantity': quantity})
    return _complete(scope, key, fingerprint, message_id=message.pk, undo={
        'kind': 'item_remove', 'description': f'Удаление «{entry.item.name}»: {grant.character.name}, {quantity} шт.',
        'effects': [undo_history.change(grant.character, 'inventory', object=str(item_id),
                                       before=before, after=before - quantity)], 'message_ids': [message.pk]})


@_service
def grant_catalog(request, kind, object_id, character_ids, request_id, *, quantities=None):
    scope = _master(request)
    if kind not in ('event', 'item', 'action'):
        raise DomainError('Неизвестный вид записи.')
    object_id = _uuid(object_id)
    if not isinstance(character_ids, (list, tuple, set)):
        raise DomainError('Выберите получателей.')
    ids = sorted(set(str(_uuid(pk)) for pk in character_ids))
    if not ids:
        raise DomainError('Выберите получателей.')
    intent = {'kind': 'grant_catalog', 'catalog': kind, 'object': str(object_id), 'characters': ids}
    amounts = {}
    if kind == 'item':
        if quantities is not None and not isinstance(quantities, dict):
            raise DomainError('Укажите количество предметов для получателей.')
        supplied = {}
        for pk, value in (quantities or {}).items():
            try:
                supplied[str(_uuid(pk))] = value
            except DomainError:
                continue  # Unselected/invalid dictionary keys are not targets.
        for pk in ids:
            try:
                amounts[pk] = _integer(supplied.get(pk, 1), 1, _maximum(InventoryEntry, 'quantity'))
            except DomainError:
                raise DomainError('Количество предметов должно быть целым положительным числом в допустимом диапазоне.') from None
        # Keep fingerprints of legacy one-per-recipient requests replayable.
        if any(value != 1 for value in amounts.values()):
            intent['quantities'] = amounts
    key, fingerprint, replay = _begin(scope, request_id, intent)
    if replay is not None:
        return replay
    obj = {'event': Event, 'item': Item, 'action': Action}[kind].objects.filter(pk=object_id).first()
    characters = list(Character.objects.filter(pk__in=ids, is_active=True).order_by('pk'))
    if obj is None or len(characters) != len(ids):
        raise DomainError('Запись или получатель недоступны.')
    recipients = []
    duplicate_recipients = []
    effects, descriptions, message_ids = [], [], []
    for character in characters:
        if kind == 'item':
            quantity = amounts[str(character.pk)]
            entry, created = InventoryEntry.objects.get_or_create(character=character, item=obj,
                                                                   defaults={'quantity': quantity})
            if not created:
                if entry.quantity > _maximum(InventoryEntry, 'quantity') - quantity:
                    raise DomainError('Достигнут предел количества предметов.')
                InventoryEntry.objects.filter(pk=entry.pk).update(quantity=F('quantity') + quantity)
            before = 0 if created else entry.quantity
        elif kind == 'action':
            _, created = CharacterAction.objects.get_or_create(character=character, action=obj)
            if not created:
                duplicate_recipients.append({'id': str(character.pk), 'name': character.name})
                continue
        if kind != 'event':
            _bump(character)
            effects.append(undo_history.change(character, 'inventory' if kind == 'item' else 'membership',
                object=str(obj.pk), **({'before': before, 'after': before + quantity} if kind == 'item' else {})))
        recipients.append(character.pk)
        descriptions.append(character.name + (f' — {amounts[str(character.pk)]} шт.' if kind == 'item' else ''))
    extra = {}
    if duplicate_recipients:
        extra.update(action_name=obj.name, duplicate_recipients=sorted(
            duplicate_recipients, key=lambda row: (row['name'], row['id'])))
    if kind == 'item':
        for recipient in recipients:
            message = create_message(recipients=[recipient], kind='item_grant', from_master=True,
                text='Выдан предмет.', item=obj, metadata={'quantity': amounts[str(recipient)]})
            extra.setdefault('message_id', message.pk)
            message_ids.append(message.pk)
    elif recipients:
        message = create_message(recipients=recipients, kind={'event': 'event', 'item': 'item_grant',
            'action': 'action_grant'}[kind], from_master=True,
            text={'event': 'Отправлено событие.', 'item': 'Выдан предмет.', 'action': 'Выдано действие.'}[kind],
            **{kind: obj})
        extra['message_id'] = message.pk
        message_ids.append(message.pk)
    title = {'item': 'Выдача предмета', 'action': 'Выдача действия/заклинания', 'event': 'Отправка события'}[kind]
    return _complete(scope, key, fingerprint, **extra, undo={
        'kind': kind + '_grant', 'description': f'{title} «{obj.name}»: ' + ', '.join(descriptions) + ('' if kind == 'item' else '.'),
        'effects': effects, 'message_ids': message_ids} if message_ids else None)


def _undo_target(entry_id):
    entry_id = _integer(entry_id, 1, 9223372036854775807)
    entry = UndoEntry.objects.order_by('-pk').first()
    if entry is None or entry.pk != entry_id:
        raise DomainError('Последнее действие изменилось или история пуста. Откройте подтверждение заново.', 'stale')
    return entry


@_service
def undo_preview(request, entry_id):
    _master(request)
    entry = _undo_target(entry_id)
    return {'status': 'confirm', 'entry_id': entry.pk, 'message': entry.description}


@_service
def undo_last(request, entry_id, request_id):
    scope = _master(request)
    entry_id = _integer(entry_id, 1, 9223372036854775807)
    key, fingerprint, replay = _begin(scope, request_id, {'kind': 'undo', 'entry': entry_id})
    if replay is not None:
        return replay
    entry = _undo_target(entry_id)
    try:
        undo_history.restore(entry)
    except undo_history.UndoConflict as exc:
        raise DomainError(str(exc), 'stale') from None
    return _complete(scope, key, fingerprint, message='Последнее действие отменено.')


@_service
def rest_characters(request, request_id):
    scope = _master(request)
    key, fingerprint, replay = _begin(scope, request_id, {'kind': 'rest'})
    if replay is not None:
        return replay
    changed_count = 0
    for character in Character.objects.filter(is_active=True):
        if character.health_current == character.health_max:
            continue
        health = {'old': character.health_current, 'new': character.health_max}
        Character.objects.filter(pk=character.pk).update(health_current=character.health_max)
        _bump(character)
        changed_count += 1
        create_message(recipients=[character.pk], kind='rest', from_master=True,
                       text='Завершён отдых.', metadata={'health': health})
    return _complete(scope, key, fingerprint, changed_count=changed_count)


@_service
def send_chat(request, *, text, character_id, as_master, request_id):
    if type(as_master) is not bool:
        raise DomainError('Некорректная роль отправителя.')
    if as_master:
        scope = _master(request)
        character_id = _uuid(character_id)
        if not Character.objects.filter(pk=character_id, is_active=True).exists():
            raise DomainError('Получатель недоступен.')
    else:
        grant = _player(request, character_id)
        character_id = grant.character_id
        scope = 'player:' + str(grant.pk)
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 10000:
        raise DomainError('Введите сообщение длиной от 1 до 10000 символов.')
    text = text.strip()
    key, fingerprint, replay = _begin(scope, request_id,
        {'kind': 'text', 'character': str(character_id), 'text': text, 'as_master': as_master})
    if replay is not None:
        return replay
    message = create_message(recipients=[character_id], kind='text', text=text, from_master=as_master,
                            sender_character_id=None if as_master else character_id)
    return _complete(scope, key, fingerprint, message_id=message.pk)


@_service
def clear_chat(request, request_id):
    scope = _master(request)
    key, fingerprint, replay = _begin(scope, request_id, {'kind': 'chat_clear'})
    if replay is not None:
        return replay
    ChatMessage.objects.all().delete()
    CharacterGrant.objects.exclude(last_read_message_id=0).update(last_read_message_id=0)
    return _complete(scope, key, fingerprint)


@_service
def mark_chat_read(request, character_id, through_id=None):
    grant = _player(request, character_id)
    latest = ChatMessage.objects.filter(recipient_links__character_id=grant.character_id).aggregate(
        latest=Max('id'))['latest'] or 0
    cursor = latest if through_id is None else min(_integer(through_id), latest)
    CharacterGrant.objects.filter(pk=grant.pk, last_read_message_id__lt=cursor).update(last_read_message_id=cursor)
    grant.refresh_from_db()
    return {'status': 'ok', 'message': 'Прочитано.', 'through_id': grant.last_read_message_id}
