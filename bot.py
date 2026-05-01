import asyncio
import datetime
import fcntl
import json
import os
import random
import re
import time
import urllib.request
import urllib.error
from typing import Optional

import discord
from discord import app_commands, ui
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

START_TIME = time.time()
INSTANCE_ID = f"{os.getpid()}-{random.randint(1000, 9999)}"

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True
bot = commands.Bot(command_prefix='!', intents=intents)

# ===== Chemins des fichiers/dossiers =====
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DATA_FILE   = os.path.join(BASE_DIR, 'data', 'panel_data.json')
DB_DIR      = os.path.join(BASE_DIR, 'panel_dbs')
OSINT_DB_DIR     = os.path.join(BASE_DIR, 'osint_dbs')
OSINT_UPLOADS_DIR = os.path.join(BASE_DIR, 'osint_uploads')
BACKUP_FILE = os.path.join(BASE_DIR, 'data', 'guild_backup.json')
DEDUPE_FILE = os.path.join(BASE_DIR, 'data', 'event_dedupe.json')

for _d in [DB_DIR, OSINT_DB_DIR, OSINT_UPLOADS_DIR, os.path.join(BASE_DIR, 'data')]:
    os.makedirs(_d, exist_ok=True)

# ===== Structure par défaut =====
DEFAULT_DATA = {
    "buttons": {},
    "order": [],
    "config": {
        "title": "g€nerat0r BY NADIR",
        "description": "Veuillez cliquer sur un des boutons pour générer.",
        "image": None,
        "log_channel": None,
        "cooldown_seconds": 300,
        "vip_cooldown_seconds": 60,
        "low_stock_threshold": 5,
        "once_per_user": False,
        "confirm_before": False,
        "show_stock_on_button": True,
        "welcome_channel": None,
        "goodbye_channel": None,
        "status_required_text": None,
        "status_role_id": None,
        "status_category_id": None,
        "tickets_open_category": None,
        "tickets_archive_category": None,
        "tickets_staff_role_ids": [],
        "word_filter_enabled": True,
        "auto_role_ids": [],
        "bump_reminder_channel": None,
        "bump_reminder_role": None,
        "bump_next_time": 0,
        "owner_id": None,
    },
    "stats": {},
    "vips": [],
    "user_cooldowns": {},
    "nocooldown_users": [],
    "giveaways": {},
    "osint": {"buttons": {}, "order": []},
}

STYLE_MAP = {
    "primary":   discord.ButtonStyle.primary,
    "success":   discord.ButtonStyle.success,
    "danger":    discord.ButtonStyle.danger,
    "secondary": discord.ButtonStyle.secondary,
}


# ===== Helpers données =====

def load_data():
    if not os.path.exists(DATA_FILE):
        return json.loads(json.dumps(DEFAULT_DATA))
    with open(DATA_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)
    for k, v in DEFAULT_DATA.items():
        if k not in data:
            data[k] = json.loads(json.dumps(v))
    for k, v in DEFAULT_DATA["config"].items():
        if k not in data["config"]:
            data["config"][k] = v
    return data


def save_data(data):
    with open(DATA_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def safe_filename(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9_-]+', '_', name)


def db_path(name: str) -> str:
    return os.path.join(DB_DIR, f'{safe_filename(name)}.txt')


def read_lines(name: str):
    path = db_path(name)
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8') as f:
        return [l for l in f.read().splitlines() if l.strip()]


def write_lines(name: str, lines):
    with open(db_path(name), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


# ===== Helpers OSINT =====

def osint_db_path(button_name: str, file_basename: str) -> str:
    safe_btn = safe_filename(button_name)
    safe_file = safe_filename(file_basename) + '.txt'
    btn_dir = os.path.join(OSINT_DB_DIR, safe_btn)
    os.makedirs(btn_dir, exist_ok=True)
    return os.path.join(btn_dir, safe_file)


def normalize_osint(s: str) -> str:
    if not s:
        return ''
    import unicodedata
    s = s.lower().strip()
    s = ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')
    s = re.sub(r'\s+', ' ', s)
    return s


def parse_fiches_from_text(text: str):
    text = text.replace('\r\n', '\n').replace('\r', '\n').strip()
    if not text:
        return []
    blocks = re.split(r'\n[ \t]*\n+', text)
    blocks = [b.strip() for b in blocks if b.strip()]
    if len(blocks) > 1:
        return blocks
    blocks = re.split(r'\n\s*[-=*_#]{3,}\s*\n', text)
    blocks = [b.strip() for b in blocks if b.strip()]
    if len(blocks) > 1:
        return blocks
    return [text]


def fiche_matches(fiche: str, criteria) -> bool:
    norm = normalize_osint(fiche)
    has_one = False
    for crit in criteria:
        if not crit or not crit.strip():
            continue
        has_one = True
        if normalize_osint(crit) not in norm:
            return False
    return has_one


def search_osint(button_name: str, criteria):
    data = load_data()
    osint = data.get("osint", {"buttons": {}, "order": []})
    btn = osint.get("buttons", {}).get(button_name)
    if not btn:
        return []
    db_files = btn.get("db_files", [])
    if not db_files:
        return []
    matches = []
    for path in db_files:
        if not os.path.exists(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
        except Exception:
            continue
        for fiche in parse_fiches_from_text(content):
            if fiche_matches(fiche, criteria):
                matches.append(fiche)
                if len(matches) >= 50:
                    return matches
    return matches


# ===== Déduplication d'événements =====

DEDUPE_TTL = 120


def claim_event(key: str, ttl: int = DEDUPE_TTL) -> bool:
    now = time.time()
    try:
        f = open(DEDUPE_FILE, 'a+', encoding='utf-8')
    except Exception:
        return True
    try:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        except Exception:
            pass
        f.seek(0)
        raw = f.read()
        try:
            data = json.loads(raw) if raw.strip() else {}
        except Exception:
            data = {}
        data = {k: v for k, v in data.items() if isinstance(v, (int, float)) and now - v < 3600}
        if key in data and now - data[key] < ttl:
            f.seek(0); f.truncate(); f.write(json.dumps(data))
            return False
        data[key] = now
        f.seek(0); f.truncate(); f.write(json.dumps(data))
        return True
    except Exception:
        return True
    finally:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            f.close()
        except Exception:
            pass


# ===== Logs =====

async def log_event(text: str):
    data = load_data()
    ch_id = data["config"].get("log_channel")
    if not ch_id:
        return
    try:
        ch = bot.get_channel(int(ch_id)) or await bot.fetch_channel(int(ch_id))
        await ch.send(text)
    except Exception:
        pass


# ===== DM Owner =====

async def dm_owner(guild: discord.Guild, message: str):
    try:
        owner = guild.owner or await bot.fetch_user(guild.owner_id)
        await owner.send(message)
    except Exception:
        pass


# ===== Livraison du générateur =====

async def deliver(interaction: discord.Interaction, name: str):
    if not claim_event(f"deliver:{interaction.id}"):
        return
    data = load_data()
    cfg = data["config"]
    user_id = str(interaction.user.id)
    now = int(time.time())

    if name not in data["buttons"]:
        await interaction.response.send_message(f"❌ Bouton **{name}** introuvable.", ephemeral=True)
        return

    stats = data["stats"].setdefault(name, {"total_clicks": 0, "users": {}})

    if cfg["once_per_user"] and user_id in stats["users"]:
        await interaction.response.send_message(f"❌ Tu as déjà généré sur **{name}**.", ephemeral=True)
        return

    is_nocd = user_id in data.get("nocooldown_users", [])
    is_vip  = user_id in data.get("vips", [])
    if is_nocd:
        cooldown = 0
    else:
        cooldown = cfg.get("vip_cooldown_seconds", 60) if is_vip else cfg.get("cooldown_seconds", 300)
    user_cooldowns = data.setdefault("user_cooldowns", {})
    last_global = user_cooldowns.get(user_id, 0)
    remaining = (last_global + cooldown) - now
    if cooldown > 0 and remaining > 0:
        mins, secs = divmod(remaining, 60)
        time_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"
        vip_tag = " (VIP)" if is_vip else ""
        await interaction.response.send_message(
            f"⏱️ Cooldown{vip_tag} : encore **{time_str}** avant de regénérer.", ephemeral=True
        )
        return

    lines = read_lines(name)
    if not lines:
        await interaction.response.send_message(f"❌ Plus de stocks pour **{name}**.", ephemeral=True)
        return

    line = lines[0]
    remaining_lines = lines[1:]
    write_lines(name, remaining_lines)

    try:
        await interaction.user.send(f"**{name}** :\n```{line}```")
    except discord.Forbidden:
        write_lines(name, [line] + remaining_lines)
        await interaction.response.send_message(
            "❌ Je ne peux pas t'envoyer de MP. Active les MP des membres du serveur.", ephemeral=True
        )
        return

    stats["total_clicks"] += 1
    user_stats = stats["users"].setdefault(user_id, {"count": 0, "last_click": 0})
    user_stats["count"] += 1
    user_stats["last_click"] = now
    user_cooldowns[user_id] = now
    save_data(data)

    await interaction.response.send_message(
        f"✅ Envoyé en MP. Stock restant : **{len(remaining_lines)}**", ephemeral=True
    )
    await log_event(
        f"📤 <@{interaction.user.id}> a généré sur **{name}** "
        f"(stock restant : {len(remaining_lines)})"
    )

    threshold = cfg.get("low_stock_threshold", 5)
    if threshold > 0 and 0 < len(remaining_lines) <= threshold:
        await log_event(f"⚠️ Stock bas pour **{name}** : il reste **{len(remaining_lines)}** entrées.")
    if len(remaining_lines) == 0:
        await log_event(f"🚨 **{name}** est vide !")


async def handle_panel_click(interaction: discord.Interaction, name: str):
    data = load_data()
    if data["config"].get("confirm_before"):
        view = ui.View(timeout=60)
        view.add_item(PanelConfirmButton(name))
        await interaction.response.send_message(
            f"Confirme la génération sur **{name}** ?", view=view, ephemeral=True
        )
    else:
        await deliver(interaction, name)


# ===== Boutons UI =====

class PanelButton(ui.DynamicItem[ui.Button], template=r'panel:(?P<name>.+)'):
    def __init__(self, name, style=discord.ButtonStyle.primary, emoji=None, label=None, disabled=False):
        self.name = name
        super().__init__(ui.Button(
            label=(label or name)[:80],
            style=style,
            custom_id=f'panel:{name}',
            emoji=emoji,
            disabled=disabled,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match['name'])

    async def callback(self, interaction: discord.Interaction):
        await handle_panel_click(interaction, self.name)


class PanelConfirmButton(ui.DynamicItem[ui.Button], template=r'panel_confirm:(?P<name>.+)'):
    def __init__(self, name):
        self.name = name
        super().__init__(ui.Button(
            label=f"Confirmer {name}"[:80],
            style=discord.ButtonStyle.success,
            custom_id=f'panel_confirm:{name}',
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match['name'])

    async def callback(self, interaction: discord.Interaction):
        await deliver(interaction, self.name)


class TicketCreateButton(ui.DynamicItem[ui.Button], template=r'ticket:create'):
    def __init__(self):
        super().__init__(ui.Button(
            label="Créer un ticket",
            style=discord.ButtonStyle.primary,
            custom_id='ticket:create',
            emoji='🎫',
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await create_ticket(interaction)


class TicketCloseButton(ui.DynamicItem[ui.Button], template=r'ticket:close'):
    def __init__(self):
        super().__init__(ui.Button(
            label="Close",
            style=discord.ButtonStyle.secondary,
            custom_id='ticket:close',
            emoji='🔒',
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await close_ticket(interaction)


class TicketDeleteButton(ui.DynamicItem[ui.Button], template=r'ticket:delete'):
    def __init__(self):
        super().__init__(ui.Button(
            label="Delete",
            style=discord.ButtonStyle.danger,
            custom_id='ticket:delete',
            emoji='🗑️',
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await delete_ticket(interaction)


class OsintPanelButton(ui.DynamicItem[ui.Button], template=r'osint:(?P<name>.+)'):
    def __init__(self, name):
        self.name = name
        super().__init__(ui.Button(
            label=name[:80],
            style=discord.ButtonStyle.primary,
            custom_id=f'osint:{name}',
            emoji='🔍',
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match['name'])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(OsintSearchModal(self.name))


# ===== Modal OSINT =====

class OsintSearchModal(ui.Modal):
    prenom         = ui.TextInput(label="Prénom",            placeholder="Facultatif", required=False, max_length=100)
    nom            = ui.TextInput(label="Nom",               placeholder="Facultatif", required=False, max_length=100)
    date_naissance = ui.TextInput(label="Date de naissance", placeholder="Facultatif (ex: 15 05 2012)", required=False, max_length=50)
    annee_naissance= ui.TextInput(label="Année de naissance",placeholder="Facultatif (ex: 2012)", required=False, max_length=10)
    ville_cp       = ui.TextInput(label="Ville / Code postal",placeholder="Facultatif", required=False, max_length=100)

    def __init__(self, button_name: str):
        super().__init__(title=f"Recherche OSINT - {button_name}"[:45])
        self.button_name = button_name

    async def on_submit(self, interaction: discord.Interaction):
        criteria = [
            self.prenom.value, self.nom.value,
            self.date_naissance.value, self.annee_naissance.value,
            self.ville_cp.value,
        ]
        if not any(c and c.strip() for c in criteria):
            await interaction.response.send_message("❌ Tu dois remplir au moins un champ.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        matches = search_osint(self.button_name, criteria)
        if not matches:
            await interaction.followup.send(
                f"❌ Aucun résultat trouvé dans **{self.button_name}** pour ces critères.", ephemeral=True
            )
            return
        try:
            dm = await interaction.user.create_dm()
            used = []
            if self.prenom.value.strip():          used.append(f"Prénom: `{self.prenom.value.strip()}`")
            if self.nom.value.strip():             used.append(f"Nom: `{self.nom.value.strip()}`")
            if self.date_naissance.value.strip():  used.append(f"DDN: `{self.date_naissance.value.strip()}`")
            if self.annee_naissance.value.strip(): used.append(f"Année: `{self.annee_naissance.value.strip()}`")
            if self.ville_cp.value.strip():        used.append(f"Ville/CP: `{self.ville_cp.value.strip()}`")
            header = (
                f"🔍 **Résultats OSINT — {self.button_name}**\n"
                f"Critères : {' | '.join(used)}\n"
                f"**{len(matches)} fiche(s) trouvée(s)**"
            )
            await dm.send(header)
            for i, fiche in enumerate(matches, 1):
                content = fiche if len(fiche) <= 1900 else fiche[:1900] + "\n... (tronqué)"
                await dm.send(f"**━━━ Fiche {i}/{len(matches)} ━━━**\n```\n{content}\n```")
            await interaction.followup.send(f"✅ {len(matches)} résultat(s) envoyé(s) en MP.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ Je peux pas t'envoyer de MP. Active les MP des membres du serveur dans tes paramètres Discord.",
                ephemeral=True,
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Erreur lors de l'envoi des MP : {e}", ephemeral=True)


# ===== Panel builder =====

def build_panel_view(page: int = 1):
    data = load_data()
    cfg  = data["config"]
    order = data["order"]
    start = (page - 1) * 25
    chunk = order[start:start + 25]
    view  = ui.View(timeout=None)
    for name in chunk:
        b     = data["buttons"].get(name, {})
        style = STYLE_MAP.get(b.get("style", "primary"), discord.ButtonStyle.primary)
        emoji = b.get("emoji")
        stock = len(read_lines(name))
        label = f"{name} ({stock})" if cfg.get("show_stock_on_button") else name
        view.add_item(PanelButton(name, style=style, emoji=emoji, label=label, disabled=(stock == 0)))
    return view, len(order)


def build_panel_embed(page: int, total_pages: int):
    data = load_data()
    cfg  = data["config"]
    embed = discord.Embed(
        title=cfg.get("title") or "g€nerat0r",
        description=cfg.get("description") or None,
        color=0x000000,
    )
    if cfg.get("image"):
        embed.set_image(url=cfg["image"])
    if total_pages > 1:
        embed.set_footer(text=f"Page {page}/{total_pages}")
    return embed


# ===== Vérification owner =====

async def _owner_only_check(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        try:
            await interaction.response.send_message("❌ Cette commande ne fonctionne qu'en serveur.", ephemeral=True)
        except Exception:
            pass
        return False
    if interaction.user.id != interaction.guild.owner_id:
        try:
            await interaction.response.send_message("❌ Seul le propriétaire du serveur peut utiliser ce bot.", ephemeral=True)
        except Exception:
            pass
        return False
    return True


bot.tree.interaction_check = _owner_only_check


# ===== Status role =====

def member_has_required_status(member: discord.Member, required: str) -> bool:
    if not required:
        return False
    needle = required.lower()
    for activity in getattr(member, 'activities', []) or []:
        if isinstance(activity, discord.CustomActivity):
            text = (activity.name or '')
            if activity.emoji and not text:
                text = str(activity.emoji)
            if text and needle in text.lower():
                return True
    return False


async def sync_status_role(member: discord.Member):
    data = load_data()
    required = data["config"].get("status_required_text")
    role_id  = data["config"].get("status_role_id")
    if not required or not role_id:
        return
    role = member.guild.get_role(int(role_id))
    if not role:
        return
    has_status = member_has_required_status(member, required)
    has_role   = role in member.roles
    try:
        if has_status and not has_role:
            await member.add_roles(role, reason="statusrole: statut détecté")
        elif not has_status and has_role:
            await member.remove_roles(role, reason="statusrole: statut retiré")
    except (discord.Forbidden, discord.HTTPException):
        pass


# ===== Événements =====

@bot.event
async def on_presence_update(before: discord.Member, after: discord.Member):
    if after.bot:
        return
    await sync_status_role(after)


@bot.event
async def on_member_join(member: discord.Member):
    if not claim_event(f"join:{member.guild.id}:{member.id}"):
        return
    if not member.bot:
        try:
            await sync_status_role(member)
        except Exception as e:
            print(f"Erreur sync_status_role join: {e}")
    try:
        data = load_data()
    except Exception as e:
        print(f"Erreur load_data join: {e}")
        return
    if not member.bot:
        try:
            auto_ids = data["config"].get("auto_role_ids", []) or []
            me = member.guild.me
            if auto_ids and me is not None:
                roles_to_add = []
                for rid in auto_ids:
                    try:
                        role = member.guild.get_role(int(rid))
                    except (TypeError, ValueError):
                        role = None
                    if role and role < me.top_role and not role.managed:
                        roles_to_add.append(role)
                if roles_to_add:
                    try:
                        await member.add_roles(*roles_to_add, reason="Autoroles à l'arrivée")
                    except (discord.Forbidden, discord.HTTPException) as e:
                        print(f"Erreur autoroles: {e}")
        except Exception as e:
            print(f"Erreur autoroles bloc: {e}")
    try:
        ch_id = data["config"].get("welcome_channel")
        if not ch_id:
            return
        ch = bot.get_channel(int(ch_id))
        if ch is None:
            ch = await bot.fetch_channel(int(ch_id))
        count = member.guild.member_count
        await ch.send(
            f"Bienvenu {member.mention} Grace a toi on est **{count}** "
            f"j'espere que ce generateur te plaira !"
        )
    except Exception as e:
        print(f"Erreur welcome: {e}")


@bot.event
async def on_member_remove(member: discord.Member):
    if not claim_event(f"leave:{member.guild.id}:{member.id}"):
        return
    try:
        data = load_data()
    except Exception as e:
        print(f"Erreur load_data leave: {e}")
        return
    try:
        ch_id = data["config"].get("goodbye_channel")
        if not ch_id:
            return
        ch = bot.get_channel(int(ch_id))
        if ch is None:
            ch = await bot.fetch_channel(int(ch_id))
        count = member.guild.member_count
        await ch.send(
            f"merci {member.mention} d'etre passer jespere que tu reviendra "
            f"mtn on est que **{count}**"
        )
    except Exception as e:
        print(f"Erreur goodbye: {e}")


FORBIDDEN_WORDS_RE = re.compile(r'\b(gen|generator|generateur|générateur)\b', re.IGNORECASE)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    data = load_data()
    if not data["config"].get("word_filter_enabled", True):
        return
    if FORBIDDEN_WORDS_RE.search(message.content or ''):
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return
        try:
            await message.channel.send(
                f"{message.author.mention} dit **g€nerat0r** pour eviter les ban",
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except (discord.Forbidden, discord.HTTPException):
            pass


# ===== Giveaway =====

DURATION_RE    = re.compile(r'^\s*(\d+)\s*([a-zéè]+)\s*$', re.IGNORECASE)
DURATION_UNITS = {
    's': 1, 'sec': 1, 'secs': 1, 'seconde': 1, 'secondes': 1,
    'm': 60, 'min': 60, 'mins': 60, 'minute': 60, 'minutes': 60,
    'h': 3600, 'hr': 3600, 'hrs': 3600, 'heure': 3600, 'heures': 3600,
    'd': 86400, 'j': 86400, 'jour': 86400, 'jours': 86400, 'day': 86400, 'days': 86400,
    'w': 604800, 'semaine': 604800, 'semaines': 604800, 'week': 604800, 'weeks': 604800,
}


def parse_duration(s: str) -> Optional[int]:
    if not s:
        return None
    m = DURATION_RE.match(s)
    if not m:
        return None
    n    = int(m.group(1))
    unit = m.group(2).lower()
    mult = DURATION_UNITS.get(unit)
    if mult is None:
        return None
    total = n * mult
    if total <= 0 or total > 30 * 86400:
        return None
    return total


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:    return f"{seconds}s"
    if seconds < 3600:  return f"{seconds // 60}m"
    if seconds < 86400:
        h = seconds // 3600; m = (seconds % 3600) // 60
        return f"{h}h {m}m" if m else f"{h}h"
    d = seconds // 86400; h = (seconds % 86400) // 3600
    return f"{d}j {h}h" if h else f"{d}j"


def build_giveaway_embed(gw: dict, ended: bool = False) -> discord.Embed:
    end_ts     = int(gw["end_time"])
    nom        = gw.get("name") or gw.get("prize", "Giveaway")
    recompense = gw.get("prize", "?")
    parts_count = len(gw.get("participant_ids", []))
    if ended:
        embed = discord.Embed(
            title=f"🎉 {nom} — TERMINÉ",
            description=f"**Récompense :** {recompense}",
            color=discord.Color.dark_grey(),
        )
        winners = gw.get("winner_ids", [])
        if winners:
            embed.add_field(name=f"Gagnant(s) ({len(winners)})", value="\n".join(f"<@{w}>" for w in winners), inline=False)
        else:
            embed.add_field(name="Résultat", value="Aucun participant valide.", inline=False)
        embed.add_field(name="👥 Participants", value=str(parts_count), inline=True)
        embed.add_field(name="🎁 Hôte", value=f"<@{gw['host_id']}>", inline=True)
    else:
        embed = discord.Embed(
            title=f"🎉 {nom}",
            description=(
                f"**🎁 Récompense :** {recompense}\n\n"
                f"Clique sur **🎉 Participer** pour entrer !\n\n"
                f"**⏰ Fin :** <t:{end_ts}:R> (<t:{end_ts}:f>)\n"
                f"**🏆 Gagnants :** {gw['winners_count']}\n"
                f"**👤 Hôte :** <@{gw['host_id']}>"
            ),
            color=discord.Color.gold(),
        )
        embed.add_field(name="👥 Participants", value=f"**{parts_count}**", inline=True)
        embed.set_footer(text=f"ID : {gw.get('message_id', '...')}")
    return embed


class GiveawayJoinButton(ui.DynamicItem[ui.Button], template=r'gw:join:(?P<msg_id>\d+)'):
    def __init__(self, msg_id: int):
        super().__init__(ui.Button(
            style=discord.ButtonStyle.success,
            label="🎉 Participer",
            custom_id=f"gw:join:{msg_id}",
        ))
        self.msg_id = msg_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match['msg_id']))

    async def callback(self, interaction: discord.Interaction):
        data = load_data()
        gws  = data.setdefault("giveaways", {})
        gw   = gws.get(str(self.msg_id))
        if not gw or gw.get("ended"):
            await interaction.response.send_message("❌ Ce giveaway est terminé ou introuvable.", ephemeral=True)
            return
        uid   = interaction.user.id
        parts = gw.setdefault("participant_ids", [])
        if uid in parts:
            parts.remove(uid)
            save_data(data)
            await interaction.response.send_message("❌ Tu as quitté le giveaway.", ephemeral=True)
        else:
            parts.append(uid)
            save_data(data)
            await interaction.response.send_message(f"✅ Tu participes au giveaway pour **{gw['prize']}** !", ephemeral=True)
        try:
            ch  = interaction.channel
            msg = await ch.fetch_message(int(self.msg_id))
            await msg.edit(embed=build_giveaway_embed(gw))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


async def end_giveaway(message_id: str, force_winners: Optional[int] = None) -> Optional[dict]:
    data = load_data()
    gws  = data.setdefault("giveaways", {})
    gw   = gws.get(message_id)
    if not gw:
        return None
    parts     = list(gw.get("participant_ids", []))
    n_winners = force_winners if force_winners is not None else gw["winners_count"]
    n_winners = max(1, min(n_winners, len(parts))) if parts else 0
    winners   = random.sample(parts, n_winners) if n_winners > 0 else []
    gw["winner_ids"] = winners
    gw["ended"]      = True
    save_data(data)
    try:
        ch = bot.get_channel(int(gw["channel_id"]))
        if ch is None:
            ch = await bot.fetch_channel(int(gw["channel_id"]))
        msg  = await ch.fetch_message(int(message_id))
        view = ui.View()
        btn  = ui.Button(style=discord.ButtonStyle.secondary, label="🎉 Terminé", disabled=True, custom_id=f"gw:done:{message_id}")
        view.add_item(btn)
        await msg.edit(embed=build_giveaway_embed(gw, ended=True), view=view)
        if winners:
            mentions = ", ".join(f"<@{w}>" for w in winners)
            await ch.send(
                f"🎉 Félicitations {mentions} ! Vous gagnez **{gw['prize']}** !\n🔗 {msg.jump_url}",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        else:
            await ch.send(f"😢 Personne n'a participé au giveaway pour **{gw['prize']}**.")
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
        print(f"Erreur end_giveaway: {e}")
    return gw


async def giveaway_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            data = load_data()
            now  = time.time()
            to_end = []
            for mid, gw in (data.get("giveaways") or {}).items():
                if not gw.get("ended") and gw.get("end_time", 0) <= now:
                    to_end.append(mid)
            for mid in to_end:
                try:
                    await end_giveaway(mid)
                except Exception as e:
                    print(f"Erreur giveaway_loop end {mid}: {e}")
        except Exception as e:
            print(f"Erreur giveaway_loop: {e}")
        await asyncio.sleep(15)


# ===== on_ready =====

@bot.event
async def on_ready():
    bot.add_dynamic_items(
        PanelButton, PanelConfirmButton,
        TicketCreateButton, TicketCloseButton, TicketDeleteButton,
        GiveawayJoinButton,
        OsintPanelButton,
    )
    print(f'{bot.user} connecté ! Sync slash commands...')
    try:
        synced = await bot.tree.sync()
        print(f'{len(synced)} commandes synchronisées.')
    except Exception as e:
        print(f'Erreur sync: {e}')
    try:
        await bot.change_presence(activity=discord.CustomActivity(name=".gg/KhpJDrfqM nadir on top"))
    except Exception as e:
        print(f'Erreur presence: {e}')
    if not getattr(bot, "_giveaway_loop_started", False):
        bot._giveaway_loop_started = True
        asyncio.create_task(giveaway_loop())
    print('Bot prêt !')


# ============================================================
# ===== COMMANDES =====
# ============================================================

# ===== Fun =====

@bot.tree.command(name='say', description='Le bot dit ta phrase')
async def say(interaction: discord.Interaction, message: str):
    await interaction.response.send_message(message)


@bot.tree.command(name='ulti', description='Mention @everyone + message royal')
async def ulti(interaction: discord.Interaction):
    embed = discord.Embed(
        title="👑 ROI DE LA DZ MAFIA 👑",
        description="@everyone **le roi de la dz mafia s'exprime**",
        color=0xff0000,
    )
    await interaction.response.send_message(embed=embed)


WORDS = ["slp", "fdp", "jte bz", "t pas opsec", "ngl t nul", "ratio", "L", "cap", "no cap"]


@bot.tree.command(name='instant5', description='Envoie 5 messages aléatoires instantanément')
async def instant5(interaction: discord.Interaction):
    msgs = [random.choice(WORDS) for _ in range(5)]
    await interaction.response.send_message(msgs[0])
    for m in msgs[1:]:
        try:
            await interaction.followup.send(m)
        except discord.HTTPException:
            pass


GIFS = [
    "https://tenor.com/view/cat-funny-gif-26573381",
    "https://tenor.com/view/dance-meme-gif-22001234",
    "https://tenor.com/view/cool-sunglasses-gif-15847562",
    "https://tenor.com/view/laugh-lol-gif-13579246",
    "https://tenor.com/view/fire-lit-gif-19283746",
]


@bot.tree.command(name='random', description='Envoie un GIF aléatoire')
async def random_gif(interaction: discord.Interaction):
    await interaction.response.send_message(random.choice(GIFS))


# ===== Panel — affichage =====

@bot.tree.command(name='panel', description='Affiche le panel générateur')
@app_commands.describe(page='Page à afficher (25 boutons par page)')
async def panel(interaction: discord.Interaction, page: Optional[int] = 1):
    if page is None or page < 1:
        page = 1
    view, total = build_panel_view(page)
    total_pages = max(1, (total + 24) // 25)
    if page > total_pages:
        page = total_pages
        view, _ = build_panel_view(page)
    embed = build_panel_embed(page, total_pages)
    if len(view.children) == 0:
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.response.send_message(embed=embed, view=view)


@bot.tree.command(name='panellist', description='Liste tous les boutons et leur stock')
async def panellist(interaction: discord.Interaction):
    data = load_data()
    if not data["order"]:
        await interaction.response.send_message("Aucun bouton.", ephemeral=True)
        return
    lines = []
    for name in data["order"]:
        stock  = len(read_lines(name))
        clicks = data["stats"].get(name, {}).get("total_clicks", 0)
        lines.append(f"• **{name}** — stock: `{stock}` — générations: `{clicks}`")
    embed = discord.Embed(title="Boutons du panel", description="\n".join(lines)[:4000], color=0x3498db)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name='panelstats', description='Statistiques du générateur')
async def panelstats(interaction: discord.Interaction):
    data = load_data()
    if not data["order"]:
        await interaction.response.send_message("Aucun bouton.", ephemeral=True)
        return
    total_clicks = 0
    user_totals  = {}
    lines = []
    for name in data["order"]:
        s = data["stats"].get(name, {"total_clicks": 0, "users": {}})
        total_clicks += s["total_clicks"]
        for uid, ud in s.get("users", {}).items():
            user_totals[uid] = user_totals.get(uid, 0) + ud.get("count", 0)
        stock = len(read_lines(name))
        lines.append(f"• **{name}** : {s['total_clicks']} générations — stock {stock}")
    top_users = sorted(user_totals.items(), key=lambda x: -x[1])[:5]
    top_str   = "\n".join(f"<@{uid}> : {n}" for uid, n in top_users) or "Aucun"
    embed = discord.Embed(title="📊 Stats du générateur", color=0x3498db)
    embed.add_field(name=f"Total générations : {total_clicks}", value=("\n".join(lines))[:1024] or "—", inline=False)
    embed.add_field(name="Top utilisateurs", value=top_str[:1024], inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ===== Panel — gestion =====

@bot.tree.command(name='paneladd', description='Ajoute un bouton au panel (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(bouton='Nom du bouton à ajouter')
async def paneladd(interaction: discord.Interaction, bouton: str):
    bouton = bouton.strip()
    if not bouton:
        await interaction.response.send_message("❌ Nom invalide.", ephemeral=True); return
    if len(bouton) > 50:
        await interaction.response.send_message("❌ Nom trop long (max 50).", ephemeral=True); return
    data = load_data()
    if bouton in data["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{bouton}** existe déjà.", ephemeral=True); return
    data["buttons"][bouton] = {"style": "primary", "emoji": None}
    data["order"].append(bouton)
    save_data(data)
    await interaction.response.send_message(f"✅ Bouton **{bouton}** ajouté.")


@bot.tree.command(name='panelremove', description='Supprime un bouton du panel (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(bouton='Nom du bouton à supprimer')
async def panelremove(interaction: discord.Interaction, bouton: str):
    data = load_data()
    if bouton not in data["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{bouton}** n'existe pas.", ephemeral=True); return
    del data["buttons"][bouton]
    if bouton in data["order"]:
        data["order"].remove(bouton)
    if bouton in data["stats"]:
        del data["stats"][bouton]
    save_data(data)
    p = db_path(bouton)
    if os.path.exists(p):
        os.remove(p)
    await interaction.response.send_message(f"✅ Bouton **{bouton}** supprimé.")


@bot.tree.command(name='panelclear', description='Vide le stock d\'un bouton (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(bouton='Nom du bouton à vider')
async def panelclear(interaction: discord.Interaction, bouton: str):
    data = load_data()
    if bouton not in data["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{bouton}** n'existe pas.", ephemeral=True); return
    write_lines(bouton, [])
    await interaction.response.send_message(f"✅ Stock de **{bouton}** vidé.")


# ===== /paneldb — DB multi-format avec DM owner =====

@bot.tree.command(name='paneldb', description='Ajoute une base au bouton : .txt, .json, ou pavé texte (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    bouton='Nom du bouton concerné',
    fichier='Fichier .txt ou .json à uploader (optionnel si tu colles le texte)',
)
async def paneldb(interaction: discord.Interaction, bouton: str, fichier: Optional[discord.Attachment] = None):
    bouton = bouton.strip()
    data   = load_data()
    if bouton not in data["buttons"]:
        await interaction.response.send_message(
            f"❌ Le bouton **{bouton}** n'existe pas. Utilise `/paneladd` d'abord.", ephemeral=True
        )
        return

    # === Cas 1 : fichier joint directement dans la commande ===
    if fichier is not None:
        await interaction.response.defer(ephemeral=True)
        new_lines, err = await _parse_attachment(fichier)
        if err:
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return
        if not new_lines:
            await interaction.followup.send("❌ Fichier vide ou sans lignes valides.", ephemeral=True)
            return
        existing = read_lines(bouton)
        write_lines(bouton, existing + new_lines)
        total = len(existing) + len(new_lines)
        await interaction.followup.send(
            f"✅ **{len(new_lines)}** lignes ajoutées à **{bouton}** depuis `{fichier.filename}`.\n"
            f"Stock total : **{total}**",
            ephemeral=True,
        )
        await dm_owner(
            interaction.guild,
            f"📥 J'ai bien reçu la db **{fichier.filename}** pour le bouton **{bouton}** ! tqt elle est en place ({len(new_lines)} lignes ajoutées)."
        )
        return

    # === Cas 2 : attente d'un message (fichier OU texte collé) ===
    await interaction.response.send_message(
        f"📥 **DB pour `{bouton}`** :\n"
        f"Envoie l'un des formats suivants (tu as **5 minutes**) :\n"
        f"• Un fichier **`.txt`** (une entrée par ligne)\n"
        f"• Un fichier **`.json`** (liste de strings ou objet avec clé `lines`/`data`)\n"
        f"• Colle directement le **texte** (une entrée par ligne)\n"
    )

    def check(m: discord.Message):
        return (
            m.author.id == interaction.user.id
            and m.channel.id == interaction.channel.id
            and (len(m.attachments) > 0 or bool(m.content.strip()))
        )

    try:
        msg = await bot.wait_for('message', check=check, timeout=300)
    except asyncio.TimeoutError:
        await interaction.followup.send("⏱️ Délai expiré, aucune donnée reçue.", ephemeral=True)
        return

    new_lines = []
    source_name = "pavé texte"

    if msg.attachments:
        att = msg.attachments[0]
        source_name = att.filename
        new_lines, err = await _parse_attachment(att)
        if err:
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return
    else:
        # Pavé texte collé
        new_lines = [l.strip() for l in msg.content.splitlines() if l.strip()]

    if not new_lines:
        await interaction.followup.send("❌ Aucune ligne valide trouvée.", ephemeral=True)
        return

    existing = read_lines(bouton)
    write_lines(bouton, existing + new_lines)
    total = len(existing) + len(new_lines)

    await interaction.followup.send(
        f"✅ **{len(new_lines)}** lignes ajoutées à **{bouton}** (source : `{source_name}`).\n"
        f"Stock total : **{total}**"
    )

    # DM au owner du serveur
    await dm_owner(
        interaction.guild,
        f"📥 J'ai bien reçu la db **{source_name}** pour le bouton **{bouton}** ! tqt elle est en place ({len(new_lines)} lignes ajoutées, total : {total})."
    )


async def _parse_attachment(att: discord.Attachment):
    """Retourne (lines, error_str). lines = liste de strings, error_str = None si ok."""
    if att.size > 25 * 1024 * 1024:
        return [], "Fichier trop gros (max 25 MB)."
    try:
        raw = await att.read()
    except Exception as e:
        return [], f"Erreur de téléchargement : {e}"

    filename_lower = att.filename.lower()

    # Fichier JSON
    if filename_lower.endswith('.json'):
        try:
            text = raw.decode('utf-8', errors='replace')
            obj  = json.loads(text)
        except json.JSONDecodeError as e:
            return [], f"JSON invalide : {e}"
        lines = _extract_lines_from_json(obj)
        if lines is None:
            return [], "JSON non reconnu. Utilise une liste de strings, ou un objet avec clé `lines` ou `data`."
        return lines, None

    # Fichier texte (.txt ou autre)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        try:
            text = raw.decode('latin-1')
        except Exception:
            text = raw.decode('utf-8', errors='replace')

    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines, None


def _extract_lines_from_json(obj) -> Optional[list]:
    """Extrait une liste de strings depuis un JSON quelconque."""
    if isinstance(obj, list):
        # liste de strings
        result = [str(x).strip() for x in obj if str(x).strip()]
        return result if result else None
    if isinstance(obj, dict):
        for key in ('lines', 'data', 'entries', 'items', 'accounts', 'combos', 'list'):
            if key in obj and isinstance(obj[key], list):
                result = [str(x).strip() for x in obj[key] if str(x).strip()]
                return result if result else None
        # Tente de sérialiser chaque valeur en ligne
        result = [f"{k}:{v}".strip() for k, v in obj.items() if str(v).strip()]
        return result if result else None
    return None


# ===== Panel — apparence =====

@bot.tree.command(name='panelstyle', description='Change la couleur d\'un bouton (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(bouton='Nom du bouton', style='Couleur')
@app_commands.choices(style=[
    app_commands.Choice(name='Bleu',  value='primary'),
    app_commands.Choice(name='Vert',  value='success'),
    app_commands.Choice(name='Rouge', value='danger'),
    app_commands.Choice(name='Gris',  value='secondary'),
])
async def panelstyle(interaction: discord.Interaction, bouton: str, style: app_commands.Choice[str]):
    data = load_data()
    if bouton not in data["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{bouton}** n'existe pas.", ephemeral=True); return
    data["buttons"][bouton]["style"] = style.value
    save_data(data)
    await interaction.response.send_message(f"✅ Style de **{bouton}** : {style.name}.")


@bot.tree.command(name='panelemoji', description='Définit un emoji devant un bouton (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(bouton='Nom du bouton', emoji='Emoji (vide pour retirer)')
async def panelemoji(interaction: discord.Interaction, bouton: str, emoji: Optional[str] = None):
    data = load_data()
    if bouton not in data["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{bouton}** n'existe pas.", ephemeral=True); return
    data["buttons"][bouton]["emoji"] = emoji.strip() if emoji else None
    save_data(data)
    await interaction.response.send_message(f"✅ Emoji de **{bouton}** mis à jour.")


@bot.tree.command(name='paneltitle', description='Change le titre de l\'embed (admin)')
@app_commands.default_permissions(manage_guild=True)
async def paneltitle(interaction: discord.Interaction, titre: str):
    data = load_data()
    data["config"]["title"] = titre[:256]
    save_data(data)
    await interaction.response.send_message("✅ Titre mis à jour.")


@bot.tree.command(name='paneldesc', description='Change la description de l\'embed (admin)')
@app_commands.default_permissions(manage_guild=True)
async def paneldesc(interaction: discord.Interaction, description: str):
    data = load_data()
    data["config"]["description"] = description[:2000]
    save_data(data)
    await interaction.response.send_message("✅ Description mise à jour.")


@bot.tree.command(name='panelimage', description='Définit l\'image de l\'embed (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(url='URL de l\'image (vide pour retirer)')
async def panelimage(interaction: discord.Interaction, url: Optional[str] = None):
    data = load_data()
    data["config"]["image"] = url.strip() if url else None
    save_data(data)
    await interaction.response.send_message("✅ Image mise à jour.")


# ===== Panel — config =====

@bot.tree.command(name='panellog', description='Définit le salon de logs (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(channel='Salon où poster les logs (vide pour désactiver)')
async def panellog(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
    data = load_data()
    data["config"]["log_channel"] = str(channel.id) if channel else None
    save_data(data)
    await interaction.response.send_message(f"✅ Logs dans {channel.mention}." if channel else "✅ Logs désactivés.")


@bot.tree.command(name='panelcooldown', description='Cooldown entre clics par utilisateur (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(secondes='Nombre de secondes (0 = désactivé)')
async def panelcooldown(interaction: discord.Interaction, secondes: int):
    if secondes < 0 or secondes > 86400:
        await interaction.response.send_message("❌ Entre 0 et 86400.", ephemeral=True); return
    data = load_data()
    data["config"]["cooldown_seconds"] = secondes
    save_data(data)
    await interaction.response.send_message(f"✅ Cooldown : **{secondes}s**.")


@bot.tree.command(name='panelthreshold', description='Seuil d\'alerte stock bas (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(seuil='Seuil sous lequel une alerte est envoyée (0 = désactivé)')
async def panelthreshold(interaction: discord.Interaction, seuil: int):
    if seuil < 0:
        await interaction.response.send_message("❌ Doit être ≥ 0.", ephemeral=True); return
    data = load_data()
    data["config"]["low_stock_threshold"] = seuil
    save_data(data)
    await interaction.response.send_message(f"✅ Seuil d'alerte : **{seuil}**.")


@bot.tree.command(name='panelonce', description='Une seule génération par utilisateur (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(actif='Activer ou non')
async def panelonce(interaction: discord.Interaction, actif: bool):
    data = load_data()
    data["config"]["once_per_user"] = actif
    save_data(data)
    await interaction.response.send_message(f"✅ Mode 'une fois par user' : **{actif}**.")


@bot.tree.command(name='panelconfirm', description='Confirmation avant génération (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(actif='Activer ou non')
async def panelconfirm(interaction: discord.Interaction, actif: bool):
    data = load_data()
    data["config"]["confirm_before"] = actif
    save_data(data)
    await interaction.response.send_message(f"✅ Confirmation avant clic : **{actif}**.")


# ===== VIP =====

@bot.tree.command(name='vipadd', description='Passe un utilisateur en VIP (cooldown réduit) (admin)')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(user='Utilisateur à passer VIP')
async def vipadd(interaction: discord.Interaction, user: discord.User):
    data = load_data()
    vips = data.setdefault("vips", [])
    uid  = str(user.id)
    if uid in vips:
        await interaction.response.send_message(f"❌ {user.mention} est déjà VIP.", ephemeral=True); return
    vips.append(uid)
    save_data(data)
    vip_cd    = data["config"].get("vip_cooldown_seconds", 60)
    normal_cd = data["config"].get("cooldown_seconds", 300)
    await interaction.response.send_message(
        f"✅ {user.mention} est maintenant **VIP** (cooldown : **{vip_cd}s** au lieu de **{normal_cd}s**)."
    )


@bot.tree.command(name='resetdb', description='Reset TOUS les boutons et TOUTES les bases (owner)')
async def resetdb(interaction: discord.Interaction):
    view = ui.View(timeout=30)
    async def confirm_cb(i: discord.Interaction):
        if i.user.id != interaction.user.id:
            await i.response.send_message("Pas pour toi.", ephemeral=True); return
        try:
            if os.path.exists(DATA_FILE):
                os.remove(DATA_FILE)
            for f in os.listdir(DB_DIR):
                try:
                    os.remove(os.path.join(DB_DIR, f))
                except Exception:
                    pass
            await i.response.edit_message(content="✅ Tous les boutons et bases ont été supprimés.", view=None)
        except Exception as e:
            await i.response.edit_message(content=f"❌ Erreur : {e}", view=None)
    btn = ui.Button(label="CONFIRMER LE RESET", style=discord.ButtonStyle.danger)
    btn.callback = confirm_cb
    view.add_item(btn)
    await interaction.response.send_message(
        "⚠️ Cela va **supprimer tous les boutons et toutes les bases**. Confirmer ?",
        view=view, ephemeral=True,
    )


# ===== Modération =====

@bot.tree.command(name='ban', description='Ban un utilisateur du serveur (owner)')
@app_commands.describe(user="Utilisateur à bannir", raison="Raison du ban (optionnel)")
async def ban(interaction: discord.Interaction, user: discord.Member, raison: Optional[str] = None):
    if user.id == interaction.user.id:
        await interaction.response.send_message("❌ Tu ne peux pas te ban toi-même.", ephemeral=True); return
    if user.id == interaction.guild.owner_id:
        await interaction.response.send_message("❌ Impossible de ban le propriétaire.", ephemeral=True); return
    bot_member = interaction.guild.me
    if user.top_role >= bot_member.top_role:
        await interaction.response.send_message("❌ Je ne peux pas ban cet utilisateur (son rôle est ≥ au mien).", ephemeral=True); return
    try:
        await user.ban(reason=raison or f"Ban par {interaction.user}", delete_message_days=0)
        msg = f"✅ **{user}** a été banni."
        if raison:
            msg += f"\n📝 Raison : {raison}"
        await interaction.response.send_message(msg, ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Permissions insuffisantes (besoin de **Bannir des membres**).", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Erreur : {e}", ephemeral=True)


@bot.tree.command(name='mute', description='Mute (timeout) un utilisateur (owner)')
@app_commands.describe(user="Utilisateur à mute", time="Durée du mute", raison="Raison (optionnel)")
@app_commands.choices(time=[
    app_commands.Choice(name="1 heure",              value="1H"),
    app_commands.Choice(name="1 jour",               value="1J"),
    app_commands.Choice(name="1 mois (max 28 jours)",value="1M"),
])
async def mute(interaction: discord.Interaction, user: discord.Member, time: app_commands.Choice[str], raison: Optional[str] = None):
    if user.id == interaction.user.id:
        await interaction.response.send_message("❌ Tu ne peux pas te mute toi-même.", ephemeral=True); return
    if user.id == interaction.guild.owner_id:
        await interaction.response.send_message("❌ Impossible de mute le propriétaire.", ephemeral=True); return
    if user.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message("❌ Je ne peux pas mute cet utilisateur (son rôle est ≥ au mien).", ephemeral=True); return
    durations = {
        "1H": (datetime.timedelta(hours=1),  "1 heure"),
        "1J": (datetime.timedelta(days=1),   "1 jour"),
        "1M": (datetime.timedelta(days=28),  "28 jours (max Discord)"),
    }
    delta, label = durations[time.value]
    until = discord.utils.utcnow() + delta
    try:
        await user.timeout(until, reason=raison or f"Mute par {interaction.user}")
        msg = f"🔇 **{user}** a été mute pendant **{label}**."
        if raison:
            msg += f"\n📝 Raison : {raison}"
        await interaction.response.send_message(msg, ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Permissions insuffisantes (besoin de **Modérer les membres**).", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Erreur : {e}", ephemeral=True)


# ===== /lock et /unlock =====

@bot.tree.command(name='lock', description='Verrouille le salon actuel (personne ne peut écrire)')
async def lock(interaction: discord.Interaction):
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message("❌ Cette commande ne fonctionne que dans un salon texte.", ephemeral=True)
        return
    everyone  = interaction.guild.default_role
    overwrite = channel.overwrites_for(everyone)

    # Déjà lock ?
    if overwrite.send_messages is False:
        await interaction.response.send_message(
            f"🔒 Le salon {channel.mention} est **déjà verrouillé**.", ephemeral=True
        )
        return

    try:
        overwrite.send_messages             = False
        overwrite.add_reactions             = False
        overwrite.create_public_threads     = False
        overwrite.create_private_threads    = False
        overwrite.send_messages_in_threads  = False
        await channel.set_permissions(everyone, overwrite=overwrite, reason=f"Lock par {interaction.user}")
        embed = discord.Embed(
            title="🔒 Salon verrouillé",
            description=f"Ce salon est maintenant **verrouillé**. Personne ne peut écrire.\nDéverrouille avec `/unlock`.",
            color=0xe74c3c,
        )
        await interaction.response.send_message(embed=embed)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Je n'ai pas la permission de modifier ce salon.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Erreur : {e}", ephemeral=True)


@bot.tree.command(name='unlock', description='Déverrouille le salon actuel (tout le monde peut écrire)')
async def unlock(interaction: discord.Interaction):
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message("❌ Cette commande ne fonctionne que dans un salon texte.", ephemeral=True)
        return
    everyone  = interaction.guild.default_role
    overwrite = channel.overwrites_for(everyone)

    # Déjà déverrouillé ?
    if overwrite.send_messages is not False:
        await interaction.response.send_message(
            f"🔓 Le salon {channel.mention} n'est **pas verrouillé**.", ephemeral=True
        )
        return

    try:
        overwrite.send_messages             = None
        overwrite.add_reactions             = None
        overwrite.create_public_threads     = None
        overwrite.create_private_threads    = None
        overwrite.send_messages_in_threads  = None
        await channel.set_permissions(everyone, overwrite=overwrite, reason=f"Unlock par {interaction.user}")
        embed = discord.Embed(
            title="🔓 Salon déverrouillé",
            description=f"Ce salon est maintenant **déverrouillé**. Tout le monde peut écrire.",
            color=0x2ecc71,
        )
        await interaction.response.send_message(embed=embed)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Je n'ai pas la permission de modifier ce salon.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Erreur : {e}", ephemeral=True)


# ===== Join logs =====

class JoinLogsModal(ui.Modal, title="Configuration join/leave"):
    welcome_input = ui.TextInput(label="ID du salon de bienvenue", placeholder="Laisse vide ou 0 pour désactiver", required=False, max_length=25)
    goodbye_input = ui.TextInput(label="ID du salon d'au revoir",  placeholder="Laisse vide ou 0 pour désactiver", required=False, max_length=25)

    async def on_submit(self, interaction: discord.Interaction):
        data = load_data()
        msgs = []
        def parse_id(val):
            v = val.strip()
            if not v or v == "0": return None
            try: return int(v)
            except ValueError: return False
        wid = parse_id(self.welcome_input.value)
        gid = parse_id(self.goodbye_input.value)
        if wid is False or gid is False:
            await interaction.response.send_message("❌ ID invalide (mets uniquement des chiffres).", ephemeral=True); return
        if wid is not None:
            ch = interaction.guild.get_channel(wid)
            if ch is None:
                await interaction.response.send_message(f"❌ Salon de bienvenue introuvable (ID `{wid}`).", ephemeral=True); return
            data["config"]["welcome_channel"] = wid
            msgs.append(f"✅ Bienvenue → {ch.mention}")
        else:
            data["config"]["welcome_channel"] = None
            msgs.append("⚪ Bienvenue désactivé")
        if gid is not None:
            ch = interaction.guild.get_channel(gid)
            if ch is None:
                await interaction.response.send_message(f"❌ Salon d'au revoir introuvable (ID `{gid}`).", ephemeral=True); return
            data["config"]["goodbye_channel"] = gid
            msgs.append(f"✅ Au revoir → {ch.mention}")
        else:
            data["config"]["goodbye_channel"] = None
            msgs.append("⚪ Au revoir désactivé")
        save_data(data)
        await interaction.response.send_message("\n".join(msgs), ephemeral=True)


@bot.tree.command(name='joinlogs', description='Configure les salons de bienvenue et d\'au revoir (owner)')
async def joinlogs(interaction: discord.Interaction):
    data  = load_data()
    modal = JoinLogsModal()
    if data["config"].get("welcome_channel"):
        modal.welcome_input.default = str(data["config"]["welcome_channel"])
    if data["config"].get("goodbye_channel"):
        modal.goodbye_input.default = str(data["config"]["goodbye_channel"])
    await interaction.response.send_modal(modal)


# ===== Backup / Clone =====

def _serialize_overwrites(overwrites):
    out = []
    for target, perms in overwrites.items():
        allow, deny = perms.pair()
        out.append({
            "name": target.name,
            "type": "role" if isinstance(target, discord.Role) else "member",
            "id": target.id,
            "allow": allow.value,
            "deny": deny.value,
        })
    return out


def _serialize_guild(g: discord.Guild) -> dict:
    roles = []
    for r in sorted(g.roles, key=lambda r: r.position):
        if r.is_default() or r.managed:
            continue
        roles.append({"name": r.name, "permissions": r.permissions.value, "color": r.color.value, "hoist": r.hoist, "mentionable": r.mentionable, "position": r.position})
    categories = []
    for c in sorted(g.categories, key=lambda c: c.position):
        categories.append({"name": c.name, "position": c.position, "overwrites": _serialize_overwrites(c.overwrites)})
    channels = []
    for ch in g.channels:
        if isinstance(ch, discord.CategoryChannel):
            continue
        ch_type = "text"
        if isinstance(ch, discord.VoiceChannel):   ch_type = "voice"
        elif isinstance(ch, discord.StageChannel): ch_type = "stage"
        elif isinstance(ch, discord.ForumChannel): ch_type = "forum"
        channels.append({"name": ch.name, "type": ch_type, "category": ch.category.name if ch.category else None, "position": ch.position, "topic": getattr(ch, "topic", None), "nsfw": getattr(ch, "nsfw", False), "overwrites": _serialize_overwrites(ch.overwrites)})
    return {"guild_name": g.name, "saved_at": int(time.time()), "roles": roles, "categories": categories, "channels": channels}


@bot.tree.command(name='savebackup', description='Sauvegarde rôles, salons et permissions du serveur (owner)')
async def savebackup(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    backup = _serialize_guild(interaction.guild)
    with open(BACKUP_FILE, 'w', encoding='utf-8') as f:
        json.dump(backup, f, ensure_ascii=False, indent=2)
    await interaction.followup.send(
        f"✅ Backup enregistrée : **{len(backup['roles'])} rôles**, **{len(backup['categories'])} catégories**, **{len(backup['channels'])} salons**.",
        ephemeral=True,
    )


async def _do_restore(guild: discord.Guild, owner: discord.User, backup: Optional[dict] = None):
    if backup is None:
        with open(BACKUP_FILE, 'r', encoding='utf-8') as f:
            backup = json.load(f)
    bot_member = guild.me
    for ch in list(guild.channels):
        try:
            await ch.delete(reason="Restore backup"); await asyncio.sleep(0.3)
        except Exception:
            pass
    for r in list(guild.roles):
        if r.is_default() or r.managed:
            continue
        try:
            if r >= bot_member.top_role: continue
        except Exception:
            continue
        try:
            await r.delete(reason="Restore backup"); await asyncio.sleep(0.2)
        except Exception:
            pass
    name_to_role = {}
    for role_data in sorted(backup["roles"], key=lambda r: r["position"]):
        try:
            nr = await guild.create_role(
                name=role_data["name"],
                permissions=discord.Permissions(role_data["permissions"]),
                color=discord.Color(role_data["color"]),
                hoist=role_data["hoist"],
                mentionable=role_data["mentionable"],
                reason="Restore backup",
            )
            name_to_role[nr.name] = nr
            await asyncio.sleep(0.2)
        except Exception as e:
            print(f"Erreur création rôle {role_data['name']}: {e}")
    def build_overwrites(ow_list):
        overs = {}
        for o in ow_list:
            if o["type"] == "role":
                target = name_to_role.get(o["name"]) or discord.utils.get(guild.roles, name=o["name"])
            else:
                target = guild.get_member(o["id"])
            if target is None: continue
            overs[target] = discord.PermissionOverwrite.from_pair(discord.Permissions(o["allow"]), discord.Permissions(o["deny"]))
        return overs
    name_to_cat = {}
    for cat_data in sorted(backup["categories"], key=lambda c: c["position"]):
        try:
            overs = build_overwrites(cat_data["overwrites"])
            nc = await guild.create_category(name=cat_data["name"], overwrites=overs, reason="Restore backup")
            name_to_cat[nc.name] = nc
            await asyncio.sleep(0.3)
        except Exception as e:
            print(f"Erreur catégorie {cat_data['name']}: {e}")
    for ch_data in sorted(backup["channels"], key=lambda c: c["position"]):
        try:
            overs  = build_overwrites(ch_data["overwrites"])
            cat    = name_to_cat.get(ch_data["category"]) if ch_data["category"] else None
            kwargs = dict(name=ch_data["name"], overwrites=overs, category=cat, reason="Restore backup")
            if ch_data["type"] == "text":
                kwargs["topic"] = ch_data.get("topic"); kwargs["nsfw"] = ch_data.get("nsfw", False)
                await guild.create_text_channel(**kwargs)
            elif ch_data["type"] == "voice":
                await guild.create_voice_channel(**kwargs)
            elif ch_data["type"] == "stage":
                await guild.create_stage_channel(**kwargs)
            elif ch_data["type"] == "forum":
                try: await guild.create_forum(**kwargs)
                except AttributeError: await guild.create_text_channel(**kwargs)
            await asyncio.sleep(0.3)
        except Exception as e:
            print(f"Erreur channel {ch_data['name']}: {e}")
    try:
        await owner.send(f"✅ Restauration terminée sur **{guild.name}**.")
    except Exception:
        pass


@bot.tree.command(name='loadbackup', description='Restaure le serveur depuis la dernière backup (owner)')
async def loadbackup(interaction: discord.Interaction):
    if not os.path.exists(BACKUP_FILE):
        await interaction.response.send_message("❌ Aucune backup trouvée. Fais `/savebackup` d'abord.", ephemeral=True); return
    view = ui.View(timeout=60)
    async def confirm_cb(i: discord.Interaction):
        if i.user.id != interaction.user.id:
            await i.response.send_message("Pas pour toi.", ephemeral=True); return
        await i.response.edit_message(content="⏳ Restauration en cours... Tu recevras un MP à la fin.", view=None)
        try:
            await _do_restore(interaction.guild, interaction.user)
        except Exception as e:
            try: await interaction.user.send(f"❌ Erreur durant la restauration : {e}")
            except Exception: pass
    btn = ui.Button(label="CONFIRMER (DESTRUCTIF)", style=discord.ButtonStyle.danger)
    btn.callback = confirm_cb
    view.add_item(btn)
    await interaction.response.send_message(
        "⚠️ **DESTRUCTIF** : tous les rôles et salons actuels seront supprimés. Confirmer ?",
        view=view, ephemeral=True,
    )


@bot.tree.command(name='clonefrom', description='Clone un autre serveur dans celui-ci (owner)')
@app_commands.describe(source_id="ID du serveur source. Le bot doit y être présent.")
async def clonefrom(interaction: discord.Interaction, source_id: str):
    try:
        sid = int(source_id.strip())
    except ValueError:
        await interaction.response.send_message("❌ ID invalide.", ephemeral=True); return
    source = bot.get_guild(sid)
    if source is None:
        await interaction.response.send_message("❌ Le bot n'est pas dans ce serveur source.", ephemeral=True); return
    if source.id == interaction.guild.id:
        await interaction.response.send_message("❌ Source et destination identiques.", ephemeral=True); return
    dest = interaction.guild
    if not dest.me.guild_permissions.administrator:
        await interaction.response.send_message("❌ Le bot doit avoir **Administrateur** sur ce serveur.", ephemeral=True); return
    view = ui.View(timeout=60)
    async def confirm_cb(i: discord.Interaction):
        if i.user.id != interaction.user.id:
            await i.response.send_message("Pas pour toi.", ephemeral=True); return
        await i.response.edit_message(content=f"⏳ Clonage de **{source.name}** vers **{dest.name}**...", view=None)
        try:
            backup = _serialize_guild(source)
            await _do_restore(dest, interaction.user, backup=backup)
        except Exception as e:
            try: await interaction.user.send(f"❌ Erreur durant le clonage : {e}")
            except Exception: pass
    btn = ui.Button(label="CONFIRMER LE CLONAGE (DESTRUCTIF)", style=discord.ButtonStyle.danger)
    btn.callback = confirm_cb
    view.add_item(btn)
    await interaction.response.send_message(
        f"⚠️ **DESTRUCTIF**\nSource : **{source.name}** ({len(source.roles)-1} rôles, {len(source.categories)} cats, {len([c for c in source.channels if not isinstance(c, discord.CategoryChannel)])} salons)\n"
        f"Destination : **{dest.name}** (tout sera remplacé)\n\nConfirmer ?",
        view=view, ephemeral=True,
    )


# ===== Règlement / Flex / Ping =====

@bot.tree.command(name='rules', description='Affiche le règlement du serveur (owner)')
async def rules(interaction: discord.Interaction):
    g = interaction.guild
    embed = discord.Embed(title=f"📜 Règlement de {g.name}", description="Bienvenue ! Le respect du règlement est **obligatoire**.", color=discord.Color.red())
    if g.icon: embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="1️⃣ Respect", value="• Aucune insulte, harcèlement ou discrimination\n• Pas de racisme, sexisme, homophobie\n• Reste correct avec **tous** les membres", inline=False)
    embed.add_field(name="2️⃣ Spam & Flood", value="• Pas de spam de messages, mentions, emojis\n• Pas de flood en vocal\n• Pas de mention abusive @everyone ou du staff", inline=False)
    embed.add_field(name="3️⃣ Pub & Liens", value="• Aucune pub pour un autre serveur\n• Pas de lien suspect, scam ou phishing\n• Pas de DM publicitaires aux membres", inline=False)
    embed.add_field(name="4️⃣ Salons", value="• Respecte le sujet de chaque salon\n• Utilise les bons salons\n• Pas de NSFW hors des salons prévus", inline=False)
    embed.add_field(name="5️⃣ Générateur", value="• Un compte par personne, pas de multi-comptes\n• Pas de revente des comptes/codes générés\n• Respecte les cooldowns", inline=False)
    embed.add_field(name="6️⃣ Staff", value="• La décision du staff est **finale**\n• Ouvre un ticket pour signaler un problème\n• Pas de drama public", inline=False)
    embed.add_field(name="⚠️ Sanctions", value="**1ère fois** : avertissement\n**2ème fois** : mute\n**3ème fois** : kick\n**Cas grave** : ban définitif", inline=False)
    embed.set_footer(text=f"En restant sur {g.name}, tu acceptes ce règlement.")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name='flex', description='Le bot flex son créateur')
async def flex(interaction: discord.Interaction):
    owner = interaction.guild.owner
    mention = owner.mention if owner else "le owner du serveur"
    await interaction.response.send_message(f"mon createur est {mention}")


@bot.tree.command(name='ping', description='Latence, uptime et identifiant unique de l\'instance')
async def ping(interaction: discord.Interaction):
    latency_ms     = round(bot.latency * 1000)
    uptime_seconds = int(time.time() - START_TIME)
    days, rem      = divmod(uptime_seconds, 86400)
    hours, rem     = divmod(rem, 3600)
    minutes, secs  = divmod(rem, 60)
    if days > 0:     uptime_str = f"{days}j {hours}h {minutes}m {secs}s"
    elif hours > 0:  uptime_str = f"{hours}h {minutes}m {secs}s"
    elif minutes > 0:uptime_str = f"{minutes}m {secs}s"
    else:            uptime_str = f"{secs}s"
    embed = discord.Embed(title="🏓 Pong !", color=0x2ecc71)
    embed.add_field(name="Latence",    value=f"`{latency_ms} ms`", inline=True)
    embed.add_field(name="Uptime",     value=f"`{uptime_str}`",    inline=True)
    embed.add_field(name="Instance ID",value=f"`{INSTANCE_ID}`",   inline=False)
    embed.set_footer(text="Si tu vois 2 réponses avec des Instance ID différents, 2 bots tournent en parallèle.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ===== Tickets =====

async def create_ticket(interaction: discord.Interaction):
    if not claim_event(f"ticket_create:{interaction.id}"):
        return
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Hors serveur.", ephemeral=True); return
    data   = load_data()
    cat_id = data["config"].get("tickets_open_category")
    if not cat_id:
        await interaction.response.send_message("❌ Le système de tickets n'est pas configuré (catégorie ouverts manquante).", ephemeral=True); return
    category = guild.get_channel(int(cat_id))
    if not isinstance(category, discord.CategoryChannel):
        await interaction.response.send_message("❌ Catégorie tickets ouverts introuvable.", ephemeral=True); return
    existing = discord.utils.find(lambda c: c.topic == f"ticket-user:{interaction.user.id}", category.text_channels)
    if existing:
        await interaction.response.send_message(f"❌ Tu as déjà un ticket ouvert : {existing.mention}", ephemeral=True); return
    await interaction.response.defer(ephemeral=True)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me:           discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        interaction.user:   discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
    }
    for role_id in data["config"].get("tickets_staff_role_ids", []):
        role = guild.get_role(int(role_id))
        if role:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_messages=True)
    safe_name = re.sub(r'[^a-z0-9-]+', '-', interaction.user.name.lower())[:80] or 'user'
    try:
        channel = await guild.create_text_channel(
            name=f"ticket-{safe_name}", category=category, overwrites=overwrites,
            topic=f"ticket-user:{interaction.user.id}", reason=f"Ticket ouvert par {interaction.user}",
        )
    except discord.Forbidden:
        await interaction.followup.send("❌ Je n'ai pas la permission de créer un salon dans cette catégorie.", ephemeral=True); return
    except discord.HTTPException as e:
        await interaction.followup.send(f"❌ Erreur Discord : {e}", ephemeral=True); return
    embed = discord.Embed(
        title="🎫 Bienvenue dans votre ticket",
        description=(
            f"Bonjour {interaction.user.mention} !\n\n"
            "Explique ton problème et le staff te répondra dès que possible.\n\n"
            "Appuie sur **🔒 Close** pour fermer le ticket."
        ),
        color=discord.Color.blue(),
    )
    view = ui.View(timeout=None)
    view.add_item(TicketCloseButton())
    await channel.send(embed=embed, view=view)
    await interaction.followup.send(f"✅ Ticket créé : {channel.mention}", ephemeral=True)


async def close_ticket(interaction: discord.Interaction):
    channel = interaction.channel
    guild   = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Hors serveur.", ephemeral=True); return
    data          = load_data()
    archive_cat_id = data["config"].get("tickets_archive_category")
    if not archive_cat_id:
        await interaction.response.send_message("❌ Catégorie d'archive non configurée.", ephemeral=True); return
    archive_cat = guild.get_channel(int(archive_cat_id))
    if not isinstance(archive_cat, discord.CategoryChannel):
        await interaction.response.send_message("❌ Catégorie d'archive introuvable.", ephemeral=True); return
    try:
        await channel.edit(category=archive_cat, reason=f"Ticket fermé par {interaction.user}")
        await channel.set_permissions(guild.default_role, view_channel=False, send_messages=False)
        if channel.topic and channel.topic.startswith("ticket-user:"):
            uid     = int(channel.topic.split(":")[1])
            member  = guild.get_member(uid)
            if member:
                await channel.set_permissions(member, view_channel=False)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Permissions insuffisantes pour fermer ce ticket.", ephemeral=True); return
    embed = discord.Embed(
        title="🔒 Ticket fermé",
        description=f"Ticket fermé par {interaction.user.mention}.\nAppuie sur **🗑️ Delete** pour supprimer le salon.",
        color=discord.Color.orange(),
    )
    view = ui.View(timeout=None)
    view.add_item(TicketDeleteButton())
    await interaction.response.send_message(embed=embed, view=view)


async def delete_ticket(interaction: discord.Interaction):
    channel = interaction.channel
    guild   = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Hors serveur.", ephemeral=True); return
    try:
        await interaction.response.send_message("🗑️ Suppression du ticket dans 3 secondes...")
        await asyncio.sleep(3)
        await channel.delete(reason=f"Ticket supprimé par {interaction.user}")
    except discord.Forbidden:
        await interaction.response.send_message("❌ Je n'ai pas la permission de supprimer ce salon.", ephemeral=True)
    except discord.HTTPException as e:
        await interaction.followup.send(f"❌ Erreur : {e}", ephemeral=True)


@bot.tree.command(name='ticketpanel', description='Envoie le panel de création de ticket (owner)')
@app_commands.describe(
    open_cat='Catégorie des tickets ouverts (ID)',
    archive_cat='Catégorie des tickets archivés (ID)',
    staff_role='Rôle staff (ID, optionnel)',
)
async def ticketpanel(interaction: discord.Interaction, open_cat: str, archive_cat: str, staff_role: Optional[str] = None):
    guild = interaction.guild
    try:
        open_id    = int(open_cat.strip())
        archive_id = int(archive_cat.strip())
    except ValueError:
        await interaction.response.send_message("❌ IDs invalides.", ephemeral=True); return
    cat_open = guild.get_channel(open_id)
    cat_arch = guild.get_channel(archive_id)
    if not isinstance(cat_open, discord.CategoryChannel):
        await interaction.response.send_message(f"❌ Catégorie ouverts introuvable (ID `{open_id}`).", ephemeral=True); return
    if not isinstance(cat_arch, discord.CategoryChannel):
        await interaction.response.send_message(f"❌ Catégorie archive introuvable (ID `{archive_id}`).", ephemeral=True); return
    data = load_data()
    data["config"]["tickets_open_category"]    = str(open_id)
    data["config"]["tickets_archive_category"] = str(archive_id)
    if staff_role:
        try:
            rid = int(staff_role.strip())
            if rid not in data["config"]["tickets_staff_role_ids"]:
                data["config"]["tickets_staff_role_ids"].append(str(rid))
        except ValueError:
            pass
    save_data(data)
    embed = discord.Embed(
        title="🎫 Support",
        description="Clique sur **Créer un ticket** pour ouvrir un ticket et contacter le staff.",
        color=discord.Color.blue(),
    )
    view = ui.View(timeout=None)
    view.add_item(TicketCreateButton())
    await interaction.response.send_message(embed=embed, view=view)


# ===== OSINT =====

@bot.tree.command(name='panel0sint', description='Affiche le panel OSINT (owner)')
async def panel0sint(interaction: discord.Interaction):
    data  = load_data()
    osint = data.get("osint", {"buttons": {}, "order": []})
    order = osint.get("order", [])
    if not order:
        await interaction.response.send_message("❌ Aucun bouton OSINT configuré. Utilise `/0sintadd`.", ephemeral=True); return
    embed = discord.Embed(
        title="🔍 Recherche OSINT",
        description="Clique sur un bouton, remplis les champs et le bot t'enverra les résultats en MP.",
        color=0x2c3e50,
    )
    view = ui.View(timeout=None)
    for name in order[:25]:
        view.add_item(OsintPanelButton(name))
    await interaction.response.send_message(embed=embed, view=view)


@bot.tree.command(name='0sintadd', description='Ajoute un bouton au panel OSINT (owner)')
@app_commands.describe(nom="Nom du bouton à ajouter")
async def osintadd(interaction: discord.Interaction, nom: str):
    nom = nom.strip()
    if not nom:
        await interaction.response.send_message("❌ Nom invalide.", ephemeral=True); return
    if len(nom) > 80:
        await interaction.response.send_message("❌ Le nom ne peut pas dépasser 80 caractères.", ephemeral=True); return
    data = load_data()
    if "osint" not in data:
        data["osint"] = {"buttons": {}, "order": []}
    if nom in data["osint"]["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{nom}** existe déjà.", ephemeral=True); return
    if len(data["osint"]["order"]) >= 25:
        await interaction.response.send_message("❌ Limite atteinte (25 boutons max).", ephemeral=True); return
    data["osint"]["buttons"][nom] = {"db_files": []}
    data["osint"]["order"].append(nom)
    save_data(data)
    await interaction.response.send_message(
        f"✅ Bouton **{nom}** ajouté au panel OSINT.\nUtilise `/0sintdb nom:{nom} fichier:...` pour lui attacher une base.",
        ephemeral=True,
    )


@bot.tree.command(name='0sintdb', description='Attache une DB (fichier .txt) à un bouton OSINT (owner)')
@app_commands.describe(nom="Nom du bouton existant", fichier="Fichier .txt contenant la base de données")
async def osintdb(interaction: discord.Interaction, nom: str, fichier: discord.Attachment):
    nom  = nom.strip()
    data = load_data()
    if "osint" not in data:
        data["osint"] = {"buttons": {}, "order": []}
    if nom not in data["osint"]["buttons"]:
        await interaction.response.send_message(f"❌ Le bouton **{nom}** n'existe pas. Crée-le avec `/0sintadd`.", ephemeral=True); return
    if fichier.size > 25 * 1024 * 1024:
        await interaction.response.send_message("❌ Fichier trop gros (max 25 MB).", ephemeral=True); return
    await interaction.response.defer(ephemeral=True)
    try:
        raw = await fichier.read()
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur de téléchargement : {e}", ephemeral=True); return
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        try: text = raw.decode('latin-1')
        except Exception: text = raw.decode('utf-8', errors='replace')
    base = fichier.filename.rsplit('.', 1)[0]
    path = osint_db_path(nom, f"{base}_{int(time.time())}")
    try:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur d'écriture : {e}", ephemeral=True); return
    data["osint"]["buttons"][nom]["db_files"].append(path)
    save_data(data)
    fiches     = parse_fiches_from_text(text)
    total_dbs  = len(data["osint"]["buttons"][nom]["db_files"])
    await interaction.followup.send(
        f"✅ Base **{fichier.filename}** attachée au bouton **{nom}**.\n"
        f"Fiches détectées : **{len(fiches)}**\nTotal bases sur ce bouton : **{total_dbs}**",
        ephemeral=True,
    )
    # DM owner
    await dm_owner(
        interaction.guild,
        f"📥 J'ai bien reçu la db OSINT **{fichier.filename}** pour le bouton **{nom}** ! tqt elle est en place ({len(fiches)} fiches détectées)."
    )


@bot.tree.command(name='0sintdossier', description='Assigne un fichier déjà présent dans osint_uploads/ à un bouton OSINT (owner)')
@app_commands.describe(bouton="Nom du bouton OSINT existant")
async def osintdossier(interaction: discord.Interaction, bouton: str):
    bouton = bouton.strip()
    data   = load_data()
    if "osint" not in data:
        data["osint"] = {"buttons": {}, "order": []}

    if bouton not in data["osint"]["buttons"]:
        await interaction.response.send_message(
            f"❌ Le bouton OSINT **{bouton}** n'existe pas. Crée-le d'abord avec `/0sintadd`.",
            ephemeral=True,
        )
        return

    # Liste les fichiers dans osint_uploads/
    try:
        all_files = sorted([
            f for f in os.listdir(OSINT_UPLOADS_DIR)
            if os.path.isfile(os.path.join(OSINT_UPLOADS_DIR, f))
        ])
    except Exception as e:
        await interaction.response.send_message(f"❌ Impossible de lire le dossier `osint_uploads/` : {e}", ephemeral=True)
        return

    if not all_files:
        await interaction.response.send_message(
            "❌ Le dossier `osint_uploads/` est vide.\n"
            "Dépose tes fichiers `.txt` ou `.json` dedans sur Railway (via le dépôt GitHub) puis relance la commande.",
            ephemeral=True,
        )
        return

    # Formate la liste
    lines_display = "\n".join(f"• `{f}`" for f in all_files)
    await interaction.response.send_message(
        f"📂 **Fichiers disponibles dans `osint_uploads/`** ({len(all_files)} fichier(s)) :\n"
        f"{lines_display}\n\n"
        f"✏️ **Réponds avec le nom exact du fichier** à assigner au bouton **{bouton}**.\n"
        f"_(tu as 2 minutes)_"
    )

    def check(m: discord.Message):
        return (
            m.author.id == interaction.user.id
            and m.channel.id == interaction.channel.id
            and bool(m.content.strip())
        )

    try:
        msg = await bot.wait_for('message', check=check, timeout=120)
    except asyncio.TimeoutError:
        await interaction.followup.send("⏱️ Délai expiré.", ephemeral=True)
        return

    chosen = msg.content.strip()

    # Accepte avec ou sans extension si le nom correspond
    if chosen not in all_files:
        # Essaye de matcher sans se soucier de la casse
        match = next((f for f in all_files if f.lower() == chosen.lower()), None)
        if match is None:
            await interaction.followup.send(
                f"❌ Fichier **`{chosen}`** introuvable dans `osint_uploads/`.\n"
                f"Vérifie le nom exact dans la liste ci-dessus.",
                ephemeral=True,
            )
            return
        chosen = match

    src_path = os.path.join(OSINT_UPLOADS_DIR, chosen)

    # Lecture et copie vers le dossier du bouton
    try:
        with open(src_path, 'r', encoding='utf-8', errors='replace') as f:
            content = f.read()
    except Exception as e:
        await interaction.followup.send(f"❌ Impossible de lire le fichier : {e}", ephemeral=True)
        return

    # Si JSON, on convertit en texte ligne par ligne
    if chosen.lower().endswith('.json'):
        try:
            obj = json.loads(content)
            lines_json = _extract_lines_from_json(obj)
            if lines_json is None:
                await interaction.followup.send("❌ JSON non reconnu. Utilise une liste de strings ou un objet avec clé `lines`/`data`.", ephemeral=True)
                return
            content = '\n'.join(lines_json)
        except json.JSONDecodeError as e:
            await interaction.followup.send(f"❌ JSON invalide : {e}", ephemeral=True)
            return

    base    = chosen.rsplit('.', 1)[0]
    dest    = osint_db_path(bouton, f"{base}_{int(time.time())}")
    try:
        with open(dest, 'w', encoding='utf-8') as f:
            f.write(content)
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur d'écriture : {e}", ephemeral=True)
        return

    data["osint"]["buttons"][bouton]["db_files"].append(dest)
    save_data(data)

    fiches    = parse_fiches_from_text(content)
    total_dbs = len(data["osint"]["buttons"][bouton]["db_files"])

    await interaction.followup.send(
        f"✅ Fichier **`{chosen}`** assigné au bouton **{bouton}** !\n"
        f"Fiches détectées : **{len(fiches)}**\n"
        f"Total bases sur ce bouton : **{total_dbs}**"
    )

    await dm_owner(
        interaction.guild,
        f"📥 J'ai bien reçu la db **{chosen}** (depuis `osint_uploads/`) pour le bouton OSINT **{bouton}** ! tqt elle est en place ({len(fiches)} fiches détectées)."
    )


# ===== Helpers téléchargement URL =====

async def _download_gofile(url: str) -> tuple[bytes, str]:
    """Télécharge depuis gofile.io. Retourne (contenu_bytes, nom_fichier)."""
    import aiohttp
    import re as _re
    match = _re.search(r'gofile\.io/(?:d|share)/([A-Za-z0-9]+)', url)
    if not match:
        raise ValueError("Lien gofile.io invalide. Format attendu : https://gofile.io/d/XXXXXX")
    content_id = match.group(1)

    async with aiohttp.ClientSession() as session:
        # Crée un compte guest pour obtenir un token
        async with session.post("https://api.gofile.io/accounts") as resp:
            if resp.status != 200:
                raise ValueError(f"Gofile : impossible d'obtenir un token (status {resp.status})")
            acc = await resp.json()
            token = acc.get("data", {}).get("token")
            if not token:
                raise ValueError("Gofile : token introuvable dans la réponse")

        # Récupère les infos du contenu
        headers = {"Authorization": f"Bearer {token}"}
        async with session.get(
            f"https://api.gofile.io/contents/{content_id}?wt=4fd6sg89d7s6",
            headers=headers,
        ) as resp:
            if resp.status != 200:
                raise ValueError(f"Gofile : contenu introuvable (status {resp.status})")
            info = await resp.json()

        data_contents = info.get("data", {}).get("children", {})
        if not data_contents:
            raise ValueError("Gofile : aucun fichier trouvé dans ce lien")

        # Prend le premier fichier
        first = next(iter(data_contents.values()))
        file_url  = first.get("link") or first.get("downloadPage")
        file_name = first.get("name", "gofile_db.txt")
        if not file_url:
            raise ValueError("Gofile : lien de téléchargement introuvable")

        async with session.get(file_url, headers=headers) as resp:
            if resp.status != 200:
                raise ValueError(f"Gofile : erreur téléchargement fichier (status {resp.status})")
            raw = await resp.read()

    return raw, file_name


async def _download_mega(url: str) -> tuple[bytes, str]:
    """Télécharge depuis mega.nz. Retourne (contenu_bytes, nom_fichier)."""
    import tempfile, asyncio
    try:
        from mega import Mega
    except ImportError:
        raise ValueError("La bibliothèque `mega.py` n'est pas installée (pip install mega.py)")

    def _do_download():
        tmp_dir = tempfile.mkdtemp()
        m = Mega().login()
        files = m.download_url(url, dest_path=tmp_dir)
        # Retourne le chemin du fichier téléchargé
        downloaded = os.listdir(tmp_dir)
        if not downloaded:
            raise ValueError("Mega : aucun fichier téléchargé")
        path = os.path.join(tmp_dir, downloaded[0])
        with open(path, 'rb') as f:
            data = f.read()
        return data, downloaded[0]

    raw, name = await asyncio.get_event_loop().run_in_executor(None, _do_download)
    return raw, name


async def _download_direct(url: str) -> tuple[bytes, str]:
    """Téléchargement HTTP direct."""
    import aiohttp
    async with aiohttp.ClientSession() as session:
        async with session.get(url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=120)) as resp:
            if resp.status != 200:
                raise ValueError(f"Erreur HTTP {resp.status} lors du téléchargement")
            raw = await resp.read()
    name = url.rstrip('/').split('/')[-1].split('?')[0] or "db.txt"
    return raw, name


async def _download_from_url(url: str) -> tuple[bytes, str]:
    """Détecte le type de lien et télécharge."""
    url = url.strip()
    if "gofile.io" in url:
        return await _download_gofile(url)
    elif "mega.nz" in url or "mega.co.nz" in url:
        return await _download_mega(url)
    else:
        return await _download_direct(url)


# ===== /0sinturl =====

@bot.tree.command(name='0sinturl', description='Télécharge une DB depuis un lien (gofile.io, mega.nz, lien direct) et l\'assigne à un bouton OSINT')
@app_commands.describe(
    bouton="Nom du bouton OSINT existant",
    url="Lien du fichier (gofile.io / mega.nz / lien direct)",
)
async def osinturl(interaction: discord.Interaction, bouton: str, url: str):
    bouton = bouton.strip()
    data   = load_data()
    if "osint" not in data:
        data["osint"] = {"buttons": {}, "order": []}

    if bouton not in data["osint"]["buttons"]:
        await interaction.response.send_message(
            f"❌ Le bouton OSINT **{bouton}** n'existe pas. Crée-le d'abord avec `/0sintadd`.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)
    await interaction.followup.send(
        f"⏳ Téléchargement en cours depuis `{url[:80]}...`\nPatiente, les gros fichiers peuvent prendre du temps.",
        ephemeral=True,
    )

    try:
        raw, file_name = await _download_from_url(url)
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur de téléchargement : {e}", ephemeral=True)
        return

    if not raw:
        await interaction.followup.send("❌ Fichier vide.", ephemeral=True)
        return

    # Décodage
    try:
        content_str = raw.decode('utf-8')
    except UnicodeDecodeError:
        try:
            content_str = raw.decode('latin-1')
        except Exception:
            content_str = raw.decode('utf-8', errors='replace')

    # Si JSON → convertit en lignes
    if file_name.lower().endswith('.json') or content_str.lstrip().startswith(('[', '{')):
        try:
            obj = json.loads(content_str)
            lines_json = _extract_lines_from_json(obj)
            if lines_json:
                content_str = '\n'.join(lines_json)
        except (json.JSONDecodeError, Exception):
            pass  # On garde le texte brut si le JSON échoue

    # Sauvegarde
    base = file_name.rsplit('.', 1)[0] if '.' in file_name else file_name
    dest = osint_db_path(bouton, f"{base}_{int(time.time())}")
    try:
        with open(dest, 'w', encoding='utf-8') as f:
            f.write(content_str)
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur d'écriture : {e}", ephemeral=True)
        return

    data   = load_data()
    data["osint"]["buttons"][bouton]["db_files"].append(dest)
    save_data(data)

    fiches    = parse_fiches_from_text(content_str)
    total_dbs = len(data["osint"]["buttons"][bouton]["db_files"])
    taille_mb = round(len(raw) / 1024 / 1024, 2)

    await interaction.followup.send(
        f"✅ DB **`{file_name}`** téléchargée et assignée au bouton **{bouton}** !\n"
        f"Taille : **{taille_mb} MB** — Fiches détectées : **{len(fiches)}**\n"
        f"Total bases sur ce bouton : **{total_dbs}**",
        ephemeral=True,
    )

    await dm_owner(
        interaction.guild,
        f"📥 J'ai bien reçu la db **{file_name}** ({taille_mb} MB) depuis un lien pour le bouton OSINT **{bouton}** ! tqt elle est en place ({len(fiches)} fiches détectées)."
    )


# ===== Autoroles =====

@bot.tree.command(name='autoroles', description='Ajoute/Retire un rôle automatique (owner)')
@app_commands.describe(role="Rôle à ajouter ou retirer de l'auto-attribution")
async def autoroles(interaction: discord.Interaction, role: discord.Role):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Commande à utiliser dans un serveur.", ephemeral=True); return
    if role.is_default():
        await interaction.response.send_message("❌ Tu ne peux pas ajouter @everyone.", ephemeral=True); return
    if role.managed:
        await interaction.response.send_message("❌ Ce rôle est géré par une intégration.", ephemeral=True); return
    me = guild.me
    if me and role >= me.top_role:
        await interaction.response.send_message(
            f"❌ Le rôle {role.mention} est au-dessus de mon rôle le plus haut.\nPlace mon rôle au-dessus dans les paramètres.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        ); return
    data = load_data()
    auto = data["config"].setdefault("auto_role_ids", [])
    rid  = str(role.id)
    if rid in auto:
        auto.remove(rid)
        save_data(data)
        await interaction.response.send_message(f"❌ {role.mention} ne sera plus donné automatiquement.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    else:
        auto.append(rid)
        save_data(data)
        await interaction.response.send_message(f"✅ {role.mention} sera donné automatiquement à chaque nouveau membre.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name='autoroleslist', description='Liste les rôles donnés automatiquement aux nouveaux membres')
async def autoroleslist(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Commande à utiliser dans un serveur.", ephemeral=True); return
    data     = load_data()
    auto     = data["config"].get("auto_role_ids", []) or []
    if not auto:
        await interaction.response.send_message("ℹ️ Aucun rôle automatique configuré. Utilise `/autoroles` pour en ajouter.", ephemeral=True); return
    lignes     = []
    a_nettoyer = []
    for rid in auto:
        try: role = guild.get_role(int(rid))
        except (TypeError, ValueError): role = None
        if role: lignes.append(f"• {role.mention}")
        else: a_nettoyer.append(rid)
    if a_nettoyer:
        for rid in a_nettoyer: auto.remove(rid)
        save_data(data)
    if not lignes:
        await interaction.response.send_message("ℹ️ Aucun rôle automatique valide (les anciens introuvables ont été nettoyés).", ephemeral=True); return
    await interaction.response.send_message(
        "**Rôles donnés automatiquement à l'arrivée :**\n" + "\n".join(lignes),
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
    )


# ===== Status role =====

@bot.tree.command(name='statusrole', description='Accès à une catégorie selon le statut custom (owner)')
@app_commands.describe(texte='Texte à exiger dans le statut (ex: /123ABC)', categorie='Catégorie à rendre privée')
async def statusrole(interaction: discord.Interaction, texte: str, categorie: discord.CategoryChannel):
    if not claim_event(f"statusrole:{interaction.id}"): return
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("❌ Commande à utiliser dans un serveur.", ephemeral=True); return
    texte = texte.strip()
    if not texte:
        await interaction.response.send_message("❌ Le texte ne peut pas être vide.", ephemeral=True); return
    if len(texte) > 100:
        await interaction.response.send_message("❌ Texte trop long (max 100 caractères).", ephemeral=True); return
    await interaction.response.defer(ephemeral=True)
    data    = load_data()
    role_id = data["config"].get("status_role_id")
    role    = guild.get_role(int(role_id)) if role_id else None
    try:
        if role:
            if role.name != texte: await role.edit(name=texte, reason=f"statusrole rename par {interaction.user}")
        else:
            role = await guild.create_role(name=texte, reason=f"statusrole créé par {interaction.user}")
    except discord.Forbidden:
        await interaction.followup.send("❌ Je n'ai pas la permission de créer/modifier des rôles.", ephemeral=True); return
    except discord.HTTPException as e:
        await interaction.followup.send(f"❌ Erreur Discord : {e}", ephemeral=True); return
    try:
        await categorie.set_permissions(guild.default_role, view_channel=False)
        await categorie.set_permissions(role, view_channel=True)
        for ch in categorie.channels:
            try:
                await ch.set_permissions(guild.default_role, view_channel=False)
                await ch.set_permissions(role, view_channel=True)
            except (discord.Forbidden, discord.HTTPException): pass
    except discord.Forbidden:
        await interaction.followup.send("❌ Je n'ai pas la permission de modifier les permissions de la catégorie.", ephemeral=True); return
    data["config"]["status_required_text"] = texte
    data["config"]["status_role_id"]       = role.id
    data["config"]["status_category_id"]   = categorie.id
    save_data(data)
    asyncio.create_task(_sync_all_members_status(guild))
    await interaction.followup.send(
        f"✅ Configuration enregistrée.\n• Rôle : {role.mention}\n• Catégorie : **{categorie.name}**\n• Statut requis : `{texte}`",
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
    )


async def _sync_all_members_status(guild: discord.Guild):
    try:
        for member in guild.members:
            if member.bot: continue
            await sync_status_role(member)
            await asyncio.sleep(0.05)
    except Exception as e:
        print(f"Erreur sync_all: {e}")


@bot.tree.command(name='statusroleoff', description='Désactive le système de statut requis (owner)')
async def statusroleoff(interaction: discord.Interaction):
    if not claim_event(f"statusroleoff:{interaction.id}"): return
    data = load_data()
    data["config"]["status_required_text"] = None
    data["config"]["status_role_id"]       = None
    data["config"]["status_category_id"]   = None
    save_data(data)
    await interaction.response.send_message("✅ Système de statut requis désactivé.", ephemeral=True)


# ===== Help =====

@bot.tree.command(name='help', description='Affiche toutes les commandes du bot')
async def help_cmd(interaction: discord.Interaction):
    embed = discord.Embed(title="📖 Liste des commandes", color=0x3498db)
    embed.add_field(name="🎲 Fun", value="`/say` `/ulti` `/instant5` `/random` `/flex` `/ping`", inline=False)
    embed.add_field(
        name="🎛️ Panel générateur",
        value=(
            "`/panel [page]` — affiche le panel\n"
            "`/panellist` — liste les boutons et stock\n"
            "`/panelstats` — statistiques\n"
            "`/paneladd` `/panelremove` `/panelclear`\n"
            "`/paneldb bouton [fichier]` — **ajoute une DB** (.txt, .json, ou texte collé)\n"
            "`/panelstyle` `/panelemoji` `/paneltitle` `/paneldesc` `/panelimage`\n"
            "`/panellog` `/panelcooldown` `/panelthreshold` `/panelonce` `/panelconfirm`"
        ),
        inline=False,
    )
    embed.add_field(
        name="🔒 Modération salon",
        value=(
            "`/lock` — verrouille le salon (personne ne peut écrire). Dit si déjà lock.\n"
            "`/unlock` — déverrouille le salon"
        ),
        inline=False,
    )
    embed.add_field(
        name="🔨 Modération membres",
        value="`/ban user [raison]` `/mute user time [raison]` `/rules` `/joinlogs`",
        inline=False,
    )
    embed.add_field(name="⭐ VIP",       value="`/vipadd user` — cooldown réduit", inline=False)
    embed.add_field(name="🎫 Tickets",   value="`/ticketpanel` — configure et envoie le panel ticket", inline=False)
    embed.add_field(name="🎉 Giveaway",  value="`/giveaway prize duration winners` `/gend msg_id` `/greroll msg_id`", inline=False)
    embed.add_field(name="🔍 OSINT",     value="`/panel0sint` `/0sintadd` `/0sintdb` `/0sintdossier` `/0sinturl bouton url`", inline=False)
    embed.add_field(name="👤 Autoroles", value="`/autoroles role` `/autoroleslist`", inline=False)
    embed.add_field(name="🌟 Statut",    value="`/statusrole texte categorie` `/statusroleoff`", inline=False)
    embed.add_field(
        name="💾 Backup / Clone",
        value="`/savebackup` `/loadbackup` `/clonefrom source_id` `/resetdb`",
        inline=False,
    )
    embed.set_footer(text="⚠️ Toutes les commandes sont réservées au propriétaire du serveur")
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ===== Giveaway commandes =====

@bot.tree.command(name='giveaway', description='Lance un giveaway (owner)')
@app_commands.describe(
    prize='Récompense',
    duration='Durée (ex: 1h, 30min, 2j)',
    winners='Nombre de gagnants',
    name='Titre du giveaway (optionnel)',
)
async def giveaway_cmd(interaction: discord.Interaction, prize: str, duration: str, winners: int = 1, name: Optional[str] = None):
    secs = parse_duration(duration)
    if secs is None:
        await interaction.response.send_message("❌ Durée invalide. Exemples : `30min`, `1h`, `2j`, `1semaine`.", ephemeral=True); return
    if winners < 1 or winners > 20:
        await interaction.response.send_message("❌ Entre 1 et 20 gagnants.", ephemeral=True); return
    end_time = time.time() + secs
    gw = {
        "prize": prize, "name": name or prize, "end_time": end_time,
        "winners_count": winners, "host_id": interaction.user.id,
        "channel_id": interaction.channel.id, "participant_ids": [], "ended": False,
    }
    embed = build_giveaway_embed(gw)
    await interaction.response.send_message(embed=embed)
    msg = await interaction.original_response()
    gw["message_id"] = msg.id
    view = ui.View(timeout=None)
    view.add_item(GiveawayJoinButton(msg.id))
    await msg.edit(embed=embed, view=view)
    data = load_data()
    data["giveaways"][str(msg.id)] = gw
    save_data(data)


@bot.tree.command(name='gend', description='Termine un giveaway immédiatement (owner)')
@app_commands.describe(msg_id='ID du message du giveaway')
async def gend(interaction: discord.Interaction, msg_id: str):
    try:
        mid = str(int(msg_id.strip()))
    except ValueError:
        await interaction.response.send_message("❌ ID invalide.", ephemeral=True); return
    await interaction.response.defer(ephemeral=True)
    gw = await end_giveaway(mid)
    if gw is None:
        await interaction.followup.send("❌ Giveaway introuvable.", ephemeral=True); return
    await interaction.followup.send("✅ Giveaway terminé.", ephemeral=True)


@bot.tree.command(name='greroll', description='Reroll les gagnants d\'un giveaway terminé (owner)')
@app_commands.describe(msg_id='ID du message du giveaway')
async def greroll(interaction: discord.Interaction, msg_id: str):
    try:
        mid = str(int(msg_id.strip()))
    except ValueError:
        await interaction.response.send_message("❌ ID invalide.", ephemeral=True); return
    await interaction.response.defer(ephemeral=True)
    data = load_data()
    gw   = data.get("giveaways", {}).get(mid)
    if not gw:
        await interaction.followup.send("❌ Giveaway introuvable.", ephemeral=True); return
    if not gw.get("ended"):
        await interaction.followup.send("❌ Ce giveaway n'est pas encore terminé.", ephemeral=True); return
    parts = list(gw.get("participant_ids", []))
    if not parts:
        await interaction.followup.send("❌ Aucun participant.", ephemeral=True); return
    n_winners = min(gw["winners_count"], len(parts))
    winners   = random.sample(parts, n_winners)
    gw["winner_ids"] = winners
    save_data(data)
    try:
        ch  = bot.get_channel(int(gw["channel_id"])) or await bot.fetch_channel(int(gw["channel_id"]))
        mentions = ", ".join(f"<@{w}>" for w in winners)
        await ch.send(f"🎉 **Reroll !** Nouveaux gagnants : {mentions} pour **{gw['prize']}** !", allowed_mentions=discord.AllowedMentions(users=True))
    except Exception:
        pass
    await interaction.followup.send(f"✅ Reroll effectué. Nouveaux gagnants : {', '.join(f'<@{w}>' for w in winners)}", ephemeral=True, allowed_mentions=discord.AllowedMentions(users=True))


# ===== Lancement =====

bot.run(TOKEN)
