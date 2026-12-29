# Domain and foundation contract

Django 5.2 project `config`, app `game`. Call `full_clean()` on untrusted input before saving; Django `save()` does not run validation. QuerySet `update()`/`bulk_create()` bypass normalization hooks: callers must normalize explicitly. Mutations and revision increments belong to later services, not model saves.

## Shared validation and naming

`game.constants`: `ABILITY_CHOICES/ABILITY_KEYS` (`str,dex,con,int,wis,cha`), `SKILL_CHOICES/SKILL_KEYS` (18 stable English keys with Russian labels), `COLOR_CHOICES`, `ACTIVATION_CHOICES`, `RESOURCE_CHOICES`, `ACTION_RESOURCE_CHOICES`, `MESSAGE_KINDS`, `IMPORT_STATUSES`.

`game.validators`: `normalize_name` = Unicode NFC, strip, casefold; `normalize_search` also collapses whitespace. Reusable `validate_abilities`, `validate_skills`, `validate_weapons`, `validate_tags`, `validate_json_dict`, `validate_digest`, `validate_relative_path`. JSON signed values reject booleans/floats/text. Weapons contain exactly five `{name,attack,damage}` rows; each row all filled or all empty, each value at most 30 characters. Paths are storage-relative and reject traversal and Windows absolute paths.

## Models

All UUID primary keys are named `id`. Every catalog has `name` (40 for actions, 30 for items and events), unique derived `normalized_name`, required `description`, string-list `tags`, derived normalized `search_text`, `revision` (default 1, minimum 1), and `updated_at`. Search includes name, description and tags. Each catalog has its own name uniqueness namespace. `Event`: `color` in red/blue/green/orange/yellow/cyan. `Item`: required `icon` -> MediaAsset PROTECT (`items`). `Action`: required `icon` PROTECT (`actions`), `activation` action/bonus/reaction/free (default action), `resource` none/spell_slot/rage/wildshape, nullable `slot_level` (1–7 required exclusively for spell_slot). Activation `free` (Бесплатно) is independent of resource: use still spends the selected resource and records the operation.

`MediaAsset`: UUID, unique 64 lowercase hex `digest`, relative `path` under MEDIA_ROOT, positive `width,height`, `created_at`. No bytes in DB; media are served through protected delivery, not a public Django media route.

`Character`: UUID, `name`, unique `normalized_name`, `revision`, `updated_at`; required `character_class` (30); nullable `portrait` -> MediaAsset SET_NULL (`portraits`); blank `backstory,traits`; six-key signed JSON `abilities,saves`; eighteen-key signed JSON `skills`; five-row `weapons`; nonnegative `health_current,health_max,speed,armor_class,proficiency_bonus`; health current may exceed maximum. `can_cast,can_rage,can_wildshape` false; `spellcasting_ability` six ability choices, required when can_cast and blank otherwise; nonnegative `spell_save_dc,spell_attack_bonus`; `is_active` false; `invitation_generation` default 1. No automatic D&D calculation.

| Model | Fields and reverse relations |
|---|---|
| CharacterResource | character CASCADE (`resources`), kind spell_slot/rage/wildshape, level (1–7 for spell slots; 0 otherwise), nonnegative current/maximum. DB checks current<=maximum and valid kind/level; unique character/kind/level. |
| InventoryEntry | character CASCADE (`inventory`), item CASCADE (`inventory_entries`), positive quantity (default 1), unique character/item. |
| CharacterAction | character CASCADE (`action_grants`), action CASCADE (`character_grants`), unique character/action. |
| CharacterInvitation | UUID, character CASCADE (`invitations`), unique token_digest SHA256, generation default1, revoked false, created_at. |
| CharacterGrant | UUID, indexed session_key (40), character CASCADE (`browser_grants`), invitation CASCADE (`browser_grants`), generation default1, revoked false, last_read_message_id default0 nonnegative, created_at. Unique session_key/character. |
| ChatMessage | BigAutoField id cursor; kind text/event/item_grant/action_grant/action_use/item_remove/health/rest; from_master false; nullable sender_character CASCADE (`sent_messages`); blank text; nullable event/item/action CASCADE (each `chat_messages`); object metadata; created_at; recipients M2M Character (`received_messages`) through MessageRecipient. |
| MessageRecipient | message CASCADE (`recipient_links`), character CASCADE (`message_receipts`), unique message/character. Removing recipient character only removes their link; deleting a structured catalog FK removes the message. No substring rewriting of text. |
| Operation | UUID, scope (255), key UUID, fingerprint (64), object result, created_at; unique scope/key. Durable idempotency only; no service yet. |
| UndoEntry | BigAutoField id gives global order; operation OneToOne CASCADE (`undo_entry`), kind (30), description, object payload with typed effects and all message IDs. At most 10 pending entries; independent of chat retention. Does not replace durable Operation. |
| ImportJob | UUID, indexed session_key (40), status staged/review/committing/complete/cancelled/failed, relative directory, objects payload/preview/choices, base_digest (64, blank permitted), created_at, updated_at. Temporary tracking excluded from domain exports. |

Implicit IDs for resource, inventory, action grant and recipient rows are BigAutoField. Other UUID fields and message IDs are as listed.

## Runtime

The process environment supplies `GAME_ADDRESS`, `DJANGO_DEBUG`, `DJANGO_SECRET_KEY`,
`MASTER_PASSWORD`, `DATA_DIR`, `MEDIA_ROOT`, `IMPORT_ROOT`, `STATIC_ROOT` and
`TIME_ZONE`. See [the environment example](../.env.example). Django reads variables
from the process environment.

The optional `serve_game` address overrides `GAME_ADDRESS`. The default is
`192.168.1.121:8000`. On a different host, supply its private IPv4 address or
use `127.0.0.1:8000` for access from the server itself.
The command adds that host to Django's allowlist and uses its exact address and
port for invitations. It applies migrations, configures the master, collects
static files and runs Waitress with `DEBUG=False` and a 64 MiB request body limit.
WhiteNoise serves files under the public `STATIC_ROOT`. It must be separate
from the media and import directories and must not contain the data directory.
`DJANGO_DEBUG` can enable development settings with `runserver`.

SQLite persists in `DATA_DIR/db.sqlite3`, uses WAL, a 20-second timeout and
IMMEDIATE transactions. `ATOMIC_REQUESTS` is off. Django uses database sessions
with a 30-day lifetime and the `dk_sessionid` and `dk_csrftoken` cookies.
`DATA_DIR/.django-secret-key` stores a generated key when the environment supplies
no key. Keep it with the local database to retain sessions and invitation signatures.

GET `/healthz/` queries SQLite and returns `{"status":"ok"}`. An unavailable
database gives HTTP 503 with `{"status":"unavailable"}`. Other methods return 405.
