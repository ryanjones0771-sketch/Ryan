#!/usr/bin/env python3
"""
R☉LEX BOT v37 — Lean & Fast
Only: Welcome (avatar card) + Group Management + Spam + Music + Core
"""

import asyncio
import json
import logging
import random
import io
import os
import re
import time
import shutil
import urllib.parse
import threading
from datetime import datetime, timezone

# V36: uvloop for 2-4x faster asyncio
try:
    import uvloop
    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
except ImportError:
    pass

import aiohttp
from telegram import (
    Update, ChatPermissions, ReactionTypeEmoji, ReactionTypeCustomEmoji,
    InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, MessageHandler, filters, ContextTypes,
    ChatMemberHandler, CallbackQueryHandler, CommandHandler
)
from telegram.error import RetryAfter, TelegramError
import subprocess

# ========== CONFIG ==========
MAIN_TOKEN = "8615867742:AAE5V5hE98YGBbHaPkRdXhpWWQQaZmWHhzM"
OWNER_ID   = 8581502899
# ============================
BOT_NAME   = "R☉LEX BOT"
BOT_TAG    = "Powered by R☉LEX"
POWERED_BY = "Powered by R☉LEX"

# ---------- LOGGING ----------
log_buffer = []
class BufferHandler(logging.Handler):
    def emit(self, record):
        log_buffer.append(self.format(record))
        if len(log_buffer) > 200: log_buffer.pop(0)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger()
handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logger.handlers = [handler]
buffer_handler = BufferHandler()
buffer_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logger.addHandler(buffer_handler)

# ---------- DATA ----------
DATA_FILE = "bot_data.json"
MUSIC_DIR = "music_downloads"
os.makedirs(MUSIC_DIR, exist_ok=True)

DEFAULT_DATA = {
    "owner_id": OWNER_ID, "admins": [], "prefixes": ["/", "!", ".", "?"],
    "active_tokens": [MAIN_TOKEN], "all_chats": [],
    "local_reactions": {}, "global_reactions": {}, "target_replies": {},
    "dmuted_users": {}, "warns": {}, "renamed_commands": {},
    "welcome_enabled": {}, "chat_levels": {},
}

data_lock = asyncio.Lock()
_save_lock = threading.Lock()
_last_save_time = 0

def load_data():
    try:
        with open(DATA_FILE, "r") as f: d = json.load(f)
    except: d = DEFAULT_DATA.copy()
    for k, v in DEFAULT_DATA.items():
        if k not in d: d[k] = v
    if MAIN_TOKEN not in d["active_tokens"]: d["active_tokens"].append(MAIN_TOKEN)
    return d

def save_data(d):
    global _last_save_time
    now = time.time()
    if now - _last_save_time < 5: return
    _last_save_time = now
    def _save():
        with _save_lock:
            try:
                with open(DATA_FILE, "w") as f: json.dump(d, f, indent=2)
            except: pass
    threading.Thread(target=_save, daemon=True).start()

def force_save(d):
    global _last_save_time
    _last_save_time = 0
    with _save_lock:
        try:
            with open(DATA_FILE, "w") as f: json.dump(d, f, indent=2)
        except: pass

data = load_data()
start_time = datetime.now(timezone.utc)
running_bots = {}

# ---------- HELPER FUNCTIONS ----------
def is_admin(user_id):
    return user_id == data["owner_id"] or user_id in data["admins"]

def get_all_bots():
    return [app.bot for app in running_bots.values() if app and app.updater and app.updater.running]

def parse_command(text):
    for prefix in data["prefixes"]:
        if text.startswith(prefix):
            cmd = text[len(prefix):].strip()
            parts = cmd.split()
            command = parts[0].lower() if parts else ""
            args = parts[1:] if len(parts) > 1 else []
            if command in data.get("renamed_commands", {}):
                command = data["renamed_commands"][command]
            return command, args
    return None, None

async def reply_not_allowed(update):
    await update.message.reply_text("Only owner/admin can use this command.")

async def is_group_admin(update, context):
    """Check if user is admin in the Telegram group (or bot owner/admin)."""
    user_id = update.effective_user.id
    if is_admin(user_id): return True
    chat = update.effective_chat
    if chat and chat.type in ["group", "supergroup"]:
        try:
            member = await context.bot.get_chat_member(chat.id, user_id)
            if member.status in ["administrator", "creator"]: return True
        except: pass
    return False

async def has_required_rights(update, context, command):
    """V38: Check if the user has the SPECIFIC Telegram admin right for this command.
    E.g., /promote requires can_promote_members, /ban requires can_restrict_members."""
    user_id = update.effective_user.id
    # Bot owner/admin always has all rights
    if is_admin(user_id): return True
    chat = update.effective_chat
    if not chat or chat.type not in ["group", "supergroup"]: return False
    try:
        member = await context.bot.get_chat_member(chat.id, user_id)
        if member.status == "creator": return True  # Creator has all rights
        if member.status != "administrator": return False
        # Check specific rights based on command
        rights = {
            "ban": "can_restrict_members",
            "kick": "can_restrict_members",
            "mute": "can_restrict_members",
            "unmute": "can_restrict_members",
            "promote": "can_promote_members",
            "demote": "can_promote_members",
            "pin": "can_pin_messages",
            "purge": "can_delete_messages",
            "tagall": "can_delete_messages",  # tagall is basic admin
            "admins": None,  # Any admin can list admins
            "dmute": "can_delete_messages",
            "dunmute": "can_delete_messages",
        }
        required_right = rights.get(command)
        if required_right is None:
            return True  # No specific right needed
        return getattr(member, required_right, False) or member.status == "creator"
    except:
        return False  # Can't check = deny

# Telegram-valid reaction emojis
TELEGRAM_REACTION_EMOJIS = [
    "👍","👎","❤","🔥","🥰","👏","😁","🤔","🤯","😱","🤬","😢","🎉","🤩","🤮","💩",
    "🙏","👌","🕊","🤡","🥱","🥴","😍","🐳","❤‍🔥","🌚","🌭","💯","🤣","⚡"," Banana","🏆",
]

def get_valid_reaction_emoji(emoji):
    if emoji in TELEGRAM_REACTION_EMOJIS: return emoji
    cleaned = emoji.replace("\uFE0F","").replace("\u200D","")
    for v in TELEGRAM_REACTION_EMOJIS:
        if v.replace("\uFE0F","").replace("\u200D","") == cleaned: return v
    return "👍"

# ---------- REACT COMMANDS ----------
async def cmd_react(update, context, args):
    """React to a user's messages. Reply to user + /react [emoji]."""
    msg = update.message
    chat_id = update.effective_chat.id
    target_id = None
    emoji = "👍"
    if msg.reply_to_message:
        target_id = msg.reply_to_message.from_user.id
        if args: emoji = get_valid_reaction_emoji(args[0] if len(args) == 1 else " ".join(args))
    elif args and args[0].startswith("@"):
        try:
            user = await context.bot.get_chat(f"@{args[0].lstrip('@')}")
            target_id = user.id
            if len(args) > 1: emoji = get_valid_reaction_emoji(args[1])
        except: await msg.reply_text("User not found."); return
    else:
        await msg.reply_text("Reply to a user or use `/react @username [emoji]`\n\nValid: " + " ".join(TELEGRAM_REACTION_EMOJIS[:20]), parse_mode="Markdown"); return
    key = f"{chat_id}:{target_id}"
    data["local_reactions"][key] = emoji
    force_save(data)
    await msg.reply_text(f"Reacting with {emoji} to that user. `/stopreact` to stop.")

async def cmd_stopreact(update, context, args):
    chat_id = update.effective_chat.id
    target_id = None
    if update.message.reply_to_message:
        target_id = update.message.reply_to_message.from_user.id
    elif args and args[0].startswith("@"):
        try: target_id = (await context.bot.get_chat(f"@{args[0].lstrip('@')}")).id
        except: await update.message.reply_text("User not found."); return
    else: await update.message.reply_text("Reply or mention @username."); return
    key = f"{chat_id}:{target_id}"
    if key in data["local_reactions"]:
        del data["local_reactions"][key]; force_save(data)
        await update.message.reply_text("Reaction stopped.")
    else: await update.message.reply_text("No reaction set for that user.")

async def cmd_globalreact(update, context, args):
    if not args or not args[0].startswith("@"):
        await update.message.reply_text("Usage: `/globalreact @username [emoji]`", parse_mode="Markdown"); return
    try: user = await context.bot.get_chat(f"@{args[0].lstrip('@')}")
    except: await update.message.reply_text("User not found."); return
    emoji = get_valid_reaction_emoji(args[1]) if len(args) > 1 else "👍"
    data["global_reactions"][str(user.id)] = emoji
    force_save(data)
    await update.message.reply_text(f"Global reaction for @{user.username or user.id} set to {emoji}")

async def cmd_stopglobalreact(update, context, args):
    if not args or not args[0].startswith("@"):
        await update.message.reply_text("Usage: `/stopglobalreact @username`", parse_mode="Markdown"); return
    try: user = await context.bot.get_chat(f"@{args[0].lstrip('@')}")
    except: await update.message.reply_text("User not found."); return
    if str(user.id) in data["global_reactions"]:
        del data["global_reactions"][str(user.id)]; force_save(data)
        await update.message.reply_text("Global reaction removed.")
    else: await update.message.reply_text("No global reaction for that user.")

# ---------- DMUTE COMMAND ----------
async def cmd_dmute(update, context, args):
    """Delete every new message from a user. Reply to user + /dmute."""
    chat_id = update.effective_chat.id
    target_id = None
    if update.message.reply_to_message:
        target_id = update.message.reply_to_message.from_user.id
    elif args and args[0].startswith("@"):
        try: target_id = (await context.bot.get_chat(f"@{args[0].lstrip('@')}")).id
        except: await update.message.reply_text("User not found."); return
    elif args and args[0].lstrip("-").isdigit():
        target_id = int(args[0])
    else:
        await update.message.reply_text("Reply to a user or use `/dmute @username` or `/dmute <user_id>`", parse_mode="Markdown"); return
    data["dmuted_users"][f"{chat_id}:{target_id}"] = True
    force_save(data)
    await update.message.reply_text(f"Dmuted. Every new message from that user will be deleted. `/dunmute` to stop.")

async def cmd_dunmute(update, context, args):
    chat_id = update.effective_chat.id
    target_id = None
    if update.message.reply_to_message:
        target_id = update.message.reply_to_message.from_user.id
    elif args and args[0].startswith("@"):
        try: target_id = (await context.bot.get_chat(f"@{args[0].lstrip('@')}")).id
        except: await update.message.reply_text("User not found."); return
    elif args and args[0].lstrip("-").isdigit():
        target_id = int(args[0])
    else:
        await update.message.reply_text("Reply to a user or use `/dunmute @username`", parse_mode="Markdown"); return
    key = f"{chat_id}:{target_id}"
    if key in data["dmuted_users"]:
        del data["dmuted_users"][key]; force_save(data)
        await update.message.reply_text("Dunmuted. Messages will no longer be deleted.")
    else: await update.message.reply_text("That user is not dmuted.")

async def resolve_user(update, context, args):
    msg = update.message
    if msg.reply_to_message:
        return msg.reply_to_message.from_user
    if args and args[0].startswith("@"):
        try: return await context.bot.get_chat(f"@{args[0].lstrip('@')}")
        except: return None
    if args and args[0].lstrip("-").isdigit():
        try: return await context.bot.get_chat(int(args[0]))
        except: return None
    return None

def is_message_too_old(message):
    if not message or not message.date: return False
    msg_date = message.date
    if msg_date.tzinfo is None: msg_date = msg_date.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - msg_date).total_seconds() > 30: return True
    return False

# ---------- SPAM TASK MANAGEMENT ----------
active_tasks = {}
tasks_lock = asyncio.Lock()

def _new_task_dict():
    return {"spam": None, "nc": None, "fastnc": None, "reply": None, "picspam": None,
            "voicespam": None, "stickerspam": None, "gifspam": None, "emojispam": None,
            "status": None, "botchat": None}

async def stop_loop_in_chat(chat_id, loop_type=None):
    async with tasks_lock:
        if chat_id in active_tasks:
            if loop_type:
                t = active_tasks[chat_id].get(loop_type)
                if t: t.cancel(); active_tasks[chat_id][loop_type] = None; return True
            else:
                for t in active_tasks[chat_id].values():
                    if t: t.cancel()
                active_tasks[chat_id] = _new_task_dict(); return True
    return False

NC_EMOJIS = ["❤️","🧡","💛","💚","💙","💜","🤎","🖤","🤍","🩷"]

# ========================================================================
#  SPAM ENGINE — Nonstop, all bots independently, never give up
# ========================================================================

async def start_spam(chat_id, text):
    async with tasks_lock:
        if chat_id not in active_tasks: active_tasks[chat_id] = _new_task_dict()
        if active_tasks[chat_id]["spam"]: active_tasks[chat_id]["spam"].cancel()
    async def single_bot_spam(bot):
        while True:
            try: await asyncio.wait_for(bot.send_message(chat_id, text), timeout=5)
            except asyncio.CancelledError: break
            except RetryAfter as e: await asyncio.sleep(max(0.1, min(e.retry_after, 3)))
            except: await asyncio.sleep(0)  # V38: zero delay
    async def spam_loop():
        # V39: Get fresh bots each time — picks up restarted bots
        bots = get_all_bots()
        if not bots: return
        tasks = [asyncio.create_task(single_bot_spam(b)) for b in bots]
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in tasks: t.cancel()
    async with tasks_lock:
        active_tasks[chat_id]["spam"] = asyncio.create_task(spam_loop())
    return True

async def start_super_spam(chat_id, text, count=None):
    async with tasks_lock:
        if chat_id not in active_tasks: active_tasks[chat_id] = _new_task_dict()
        if active_tasks[chat_id].get("spam"): active_tasks[chat_id]["spam"].cancel()
    BATCH = 200  # V38: 100x fast
    async def single_bot(bot, counter):
        while True:
            try:
                batch = [asyncio.wait_for(bot.send_message(chat_id, text), timeout=3) for _ in range(BATCH)]
                await asyncio.gather(*batch, return_exceptions=True)
                counter[0] += BATCH
                if count and counter[0] >= count: break
            except asyncio.CancelledError: break
            except RetryAfter as e: await asyncio.sleep(max(0.1, min(e.retry_after, 2)))
            except: pass  # V39: zero delay, instant retry
    async def spam_loop():
        bots = get_all_bots()
        if not bots: return
        counter = [0]
        tasks = [asyncio.create_task(single_bot(b, counter)) for b in bots]
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in tasks: t.cancel()
    async with tasks_lock:
        active_tasks[chat_id]["spam"] = asyncio.create_task(spam_loop())
    return True

async def start_picspam(chat_id, query=None, photo_file_id=None):
    async with tasks_lock:
        if chat_id not in active_tasks: active_tasks[chat_id] = _new_task_dict()
        if active_tasks[chat_id].get("picspam"): active_tasks[chat_id]["picspam"].cancel()
    async def picspam_loop():
        sent = 0
        while True:
            bots = get_all_bots()
            if not bots: await asyncio.sleep(0.1); continue
            tasks = []
            for i, bot in enumerate(bots):
                if photo_file_id:
                    tasks.append(bot.send_photo(chat_id, photo_file_id, caption=f"Pic #{sent+1}"))
                elif query:
                    url = f"https://loremflickr.com/800/600/{urllib.parse.quote(query)}?random={random.randint(1,999999)}"
                    tasks.append(bot.send_photo(chat_id, url, caption=f"{query} #{sent+1}"))
                else:
                    url = f"https://picsum.photos/800/600?random={random.randint(1,999999)+i}"
                    tasks.append(bot.send_photo(chat_id, url, caption=f"Random #{sent+1}"))
            try: await asyncio.gather(*tasks, return_exceptions=True)
            except asyncio.CancelledError: break
            sent += 1
            pass  # V38: no delay
    async with tasks_lock:
        active_tasks[chat_id]["picspam"] = asyncio.create_task(picspam_loop())
    return True

async def start_nc(chat_id, base_name=None):
    """V39: 100x fast NC — all bots independently, nonstop, 0 delay.
    If main bot dies, other bots keep changing name. Dead bot keeps retrying."""
    async with tasks_lock:
        if chat_id not in active_tasks: active_tasks[chat_id] = _new_task_dict()
        if active_tasks[chat_id]["nc"]: active_tasks[chat_id]["nc"].cancel()
    
    # V39: Get base name ONCE (don't call get_chat every iteration)
    name_part = base_name
    if not name_part:
        try:
            bots_init = get_all_bots()
            if bots_init:
                chat = await asyncio.wait_for(bots_init[0].get_chat(chat_id), timeout=5)
                name_part = (chat.title or "Group").split(" ")[0]
            else:
                name_part = "Group"
        except:
            name_part = "Group"
    
    async def single_bot_nc(bot):
        """One bot's NC loop — runs nonstop, 0 delay, never gives up.
        Even if this bot gets errors, it keeps trying. Other bots run independently."""
        while True:
            try:
                # V39: No get_chat call — use pre-fetched name_part. Direct set_chat_title only.
                await asyncio.wait_for(
                    bot.set_chat_title(chat_id, f"{name_part} {random.choice(NC_EMOJIS)}"),
                    timeout=3
                )
            except asyncio.CancelledError:
                break
            except RetryAfter as e:
                # Telegram says wait — wait minimum, then retry instantly
                await asyncio.sleep(max(0.1, min(e.retry_after, 2)))
            except asyncio.TimeoutError:
                # Bot timed out — retry instantly (0 delay)
                pass
            except Exception:
                # Any error — retry instantly (0 delay)
                pass
            # V39: NO sleep between iterations — fire as fast as possible
    
    async def nc_loop():
        # V39: Continuously get fresh bot list — if a bot dies and restarts, it's picked up
        while True:
            bots = get_all_bots()
            if not bots:
                await asyncio.sleep(0.5)
                continue
            # Launch all bots as independent tasks
            bot_tasks = [asyncio.create_task(single_bot_nc(b)) for b in bots]
            # Wait — if cancelled, stop all
            try:
                await asyncio.gather(*bot_tasks, return_exceptions=True)
                break  # All bot tasks ended (shouldn't happen unless cancelled)
            except asyncio.CancelledError:
                for t in bot_tasks: t.cancel()
                break
    
    async with tasks_lock:
        active_tasks[chat_id]["nc"] = asyncio.create_task(nc_loop())
    return True

async def start_reply(chat_id, target_msg_id, reply_text):
    async with tasks_lock:
        if chat_id not in active_tasks: active_tasks[chat_id] = _new_task_dict()
        if active_tasks[chat_id]["reply"]: active_tasks[chat_id]["reply"].cancel()
    async def single_bot_reply(bot):
        while True:
            try: await asyncio.wait_for(bot.send_message(chat_id, reply_text, reply_to_message_id=target_msg_id), timeout=5)
            except asyncio.CancelledError: break
            except RetryAfter as e: await asyncio.sleep(max(0.1, min(e.retry_after, 3)))
            except: await asyncio.sleep(0)  # V38: zero delay
    async def reply_loop():
        bots = get_all_bots()
        if not bots: return
        tasks = [asyncio.create_task(single_bot_reply(b)) for b in bots]
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in tasks: t.cancel()
    async with tasks_lock:
        active_tasks[chat_id]["reply"] = asyncio.create_task(reply_loop())
    return True

# ========================================================================
#  MUSIC — JioSaavn API (fast, no yt-dlp needed)
# ========================================================================

async def cmd_play(update, context, args):
    if not args:
        await update.message.reply_text(f"**Music Player**\n\nUsage: `/play <song name>`\n\n{POWERED_BY}", parse_mode="Markdown")
        return
    query = " ".join(args)
    msg = await update.message.reply_text(f"Searching: `{query}`...", parse_mode="Markdown")
    filename = f"music_{int(time.time())}_{random.randint(1000,9999)}"
    filepath = os.path.join(MUSIC_DIR, filename)
    try:
        success, final_path, title, duration, artist, engine = False, None, query, 0, "", ""
        # Engine 1: JioSaavn
        try:
            saavn_url = f"https://jiosavanapiryden.vercel.app/api/search/songs?query={urllib.parse.quote(query)}&limit=1"
            async with aiohttp.ClientSession() as session:
                async with session.get(saavn_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status == 200:
                        results = (await resp.json()).get("data", {}).get("results", [])
                        if results:
                            track = results[0]
                            title = track.get("name", query)
                            duration = track.get("duration", 0)
                            artists = track.get("artists", {}).get("primary", [])
                            if artists: artist = artists[0].get("name", "")
                            dl_urls = track.get("downloadUrl", [])
                            download_url = None
                            for u in dl_urls:
                                if u.get("quality") == "320kbps": download_url = u.get("url", ""); break
                            if not download_url and dl_urls: download_url = dl_urls[-1].get("url", "")
                            if download_url:
                                await msg.edit_text(f"Downloading: `{title[:50]}`...", parse_mode="Markdown")
                                final_path = filepath + ".mp4"
                                async with session.get(download_url, timeout=aiohttp.ClientTimeout(total=120)) as dresp:
                                    if dresp.status == 200:
                                        with open(final_path, "wb") as f:
                                            async for chunk in dresp.content.iter_chunked(8192): f.write(chunk)
                                        if os.path.exists(final_path) and os.path.getsize(final_path) > 1000:
                                            success, engine = True, "JioSaavn"
        except: pass
        # Engine 2: yt-dlp
        if not success and shutil.which("yt-dlp"):
            await msg.edit_text("Trying yt-dlp...", parse_mode="Markdown")
            try:
                cmd = ["yt-dlp", "--extractor-args", "youtube:player_client=android",
                       "-x", "--audio-format", "mp3", "--audio-quality", "2",
                       "-o", filepath, "--no-playlist", "--no-warnings", f"ytsearch1:{query}"]
                proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                await asyncio.wait_for(proc.communicate(), timeout=120)
                for ext in [".mp3", ".m4a", ".webm"]:
                    p = filepath + ext
                    if os.path.exists(p): success, final_path, engine = True, p, "yt-dlp"; break
            except: pass
        if not success or not final_path:
            await msg.edit_text(f"Song not available. Try: `/play <song name>`\n\n{POWERED_BY}", parse_mode="Markdown")
            return
        await msg.edit_text(f"Uploading: `{title}`... Engine: `{engine}`", parse_mode="Markdown")
        with open(final_path, "rb") as f:
            cap = f"**{title}**"
            if artist: cap += f"\nArtist: {artist}"
            if duration: cap += f"\nDuration: {int(duration)//60}:{int(duration)%60:02d}"
            cap += f"\nEngine: {engine}\n\n{POWERED_BY}"
            await update.message.reply_audio(f, caption=cap, parse_mode="Markdown", title=title[:64], performer=artist or BOT_NAME)
        await msg.delete()
    except Exception as e:
        await msg.edit_text(f"Error: {e}\n\n{POWERED_BY}", parse_mode="Markdown")
    finally:
        try:
            if final_path and os.path.exists(final_path): os.remove(final_path)
        except: pass

# ========================================================================
#  WELCOME CARD — PIL with group banner + user avatar
# ========================================================================

def _load_font(size, bold=False):
    from PIL import ImageFont
    paths = ["/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    for p in paths:
        try:
            if os.path.exists(p): return ImageFont.truetype(p, size)
        except: pass
    return ImageFont.load_default()

async def generate_welcome_card(user, chat, context):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    W, H = 800, 500
    img = Image.new("RGB", (W, H), (20, 22, 30))
    draw = ImageDraw.Draw(img)
    font_title = _load_font(36, True)
    font_body = _load_font(22)
    font_small = _load_font(18)
    font_tiny = _load_font(14)
    # Background: group photo
    try:
        photos = await context.bot.get_chat_profile_photos(chat.id, limit=1)
        if photos and photos.total_count > 0:
            tg_file = await context.bot.get_file(photos.photos[0][-1].file_id)
            bio = io.BytesIO()
            await tg_file.download_to_memory(bio); bio.seek(0)
            bg = Image.open(bio).convert("RGB").resize((W, H))
            overlay = Image.new("RGB", (W, H), (0, 0, 0))
            mask = Image.new("L", (W, H), 0)
            md = ImageDraw.Draw(mask)
            for y in range(H): md.line([(0, y), (W, y)], fill=min(180 + int(y/H*70), 255))
            img = Image.composite(Image.blend(bg, overlay, 0.3), img, mask)
            draw = ImageDraw.Draw(img)
    except: pass
    if not locals().get("bg"):
        for y in range(H):
            draw.line([(0, y), (W, y)], fill=(20+int(y/H*30), 22+int(y/H*20), 30+int(y/H*60)))
    # Header
    draw.rectangle([(0, 0), (W, 60)], fill=(88, 101, 242))
    try:
        bbox = draw.textbbox((0, 0), "WELCOME", font=font_title)
        draw.text(((W - (bbox[2]-bbox[0])) // 2, 12), "WELCOME", fill=(255, 255, 255), font=font_title)
    except: pass
    # User avatar
    ax, ay, ar = W // 2, 200, 70
    loaded = False
    try:
        user_photos = await context.bot.get_user_profile_photos(user.id, limit=1)
        if user_photos and user_photos.total_count > 0:
            tg_file = await context.bot.get_file(user_photos.photos[0][-1].file_id)
            bio = io.BytesIO()
            await tg_file.download_to_memory(bio); bio.seek(0)
            avatar = Image.open(bio).convert("RGB").resize((ar*2, ar*2))
            mask = Image.new("L", (ar*2, ar*2), 0)
            ImageDraw.Draw(mask).ellipse([(0, 0), (ar*2, ar*2)], fill=255)
            img.paste(avatar, (ax-ar, ay-ar), mask)
            loaded = True
    except: pass
    if not loaded:
        draw.ellipse([(ax-ar, ay-ar), (ax+ar, ay+ar)], fill=(88, 101, 242))
        letter = (user.first_name or "U")[0].upper()
        try:
            bbox = draw.textbbox((0, 0), letter, font=font_title)
            draw.text((ax-(bbox[2]-bbox[0])//2, ay-(bbox[3]-bbox[1])//2-4), letter, fill=(255, 255, 255), font=font_title)
        except: pass
    draw.ellipse([(ax-ar-4, ay-ar-4), (ax+ar+4, ay+ar+4)], outline=(255, 255, 255), width=4)
    # Name
    name = (user.first_name or "Friend") + (f" {user.last_name}" if user.last_name else "")
    if len(name) > 30: name = name[:27] + "..."
    try:
        bbox = draw.textbbox((0, 0), name, font=font_title)
        draw.text(((W-(bbox[2]-bbox[0]))//2, 290), name, fill=(255, 255, 255), font=font_title)
    except: pass
    # Username
    uname = f"@{user.username}" if user.username else f"ID: {user.id}"
    try:
        bbox = draw.textbbox((0, 0), uname, font=font_body)
        draw.text(((W-(bbox[2]-bbox[0]))//2, 340), uname, fill=(180, 180, 200), font=font_body)
    except: pass
    # Group name
    gname = chat.title or "Our Group"
    if len(gname) > 40: gname = gname[:37] + "..."
    wtext = f"Welcome to {gname}!"
    try:
        bbox = draw.textbbox((0, 0), wtext, font=font_small)
        draw.text(((W-(bbox[2]-bbox[0]))//2, 390), wtext, fill=(200, 200, 220), font=font_small)
    except: pass
    # Member count
    try:
        mc = await context.bot.get_chat_member_count(chat.id)
        ftext = f"You are member #{mc}"
    except: ftext = "Welcome!"
    try:
        bbox = draw.textbbox((0, 0), ftext, font=font_tiny)
        draw.text(((W-(bbox[2]-bbox[0]))//2, 440), ftext, fill=(150, 150, 170), font=font_tiny)
    except: pass
    draw.text((20, H-25), POWERED_BY, fill=(100, 100, 120), font=font_tiny)
    out = io.BytesIO()
    img.save(out, format="PNG"); out.seek(0); out.name = "welcome.png"
    return out

async def welcome_new_member(update, context):
    if not update.message or not update.message.new_chat_members: return
    chat = update.effective_chat
    if not chat: return
    for user in update.message.new_chat_members:
        if user.is_bot: continue
        card = await generate_welcome_card(user, chat, context)
        if card:
            try:
                await context.bot.send_photo(chat.id, card,
                    caption=f"Welcome to **{chat.title or 'our group'}**, {user.mention_html()}!",
                    parse_mode="HTML")
                continue
            except: pass
        try:
            await context.bot.send_message(chat.id, f"Welcome to **{chat.title or 'our group'}**, {user.mention_html()}!", parse_mode="HTML")
        except: pass

# ========================================================================
#  BOT STARTUP + WATCHDOG
# ========================================================================

def save_tokens_to_file():
    try:
        with open("bot_tokens.txt", "w") as f:
            for t in data.get("active_tokens", []): f.write(t + "\n")
    except: pass

def load_tokens_from_file():
    try:
        with open("bot_tokens.txt", "r") as f: return [l.strip() for l in f if l.strip()]
    except: return []

async def build_and_start_bot(token):
    if token in running_bots: return running_bots[token]
    try:
        app = Application.builder().token(token).build()
        app.add_handler(CallbackQueryHandler(callback_handler), group=0)
        app.add_handler(CommandHandler("start", cmd_start), group=0)
        app.add_handler(MessageHandler(filters.TEXT, command_handler), group=1)
        app.add_handler(MessageHandler(filters.ALL, auto_handler), group=2)
        app.add_handler(ChatMemberHandler(chat_member_update, ChatMemberHandler.MY_CHAT_MEMBER), group=3)
        app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome_new_member), group=4)
        async def _err(update, context):
            try:
                e = str(context.error)
                if "429" in e or "Flood" in e: await asyncio.sleep(1)
            except: pass
        app.add_error_handler(_err)
        await app.initialize()
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True,
            allowed_updates=["message", "callback_query", "chat_member", "my_chat_member"],
            poll_interval=0.3, timeout=30, read_timeout=30, write_timeout=30, connect_timeout=10, pool_timeout=10)
        running_bots[token] = app
        logging.info(f"Bot ...{token[-5:]} started. Total: {len(running_bots)}")
        if len(running_bots) <= 1:
            try: await app.bot.set_my_name(BOT_NAME)
            except: pass
            try: await app.bot.set_my_description(POWERED_BY)
            except: pass
            try: await setup_bot_commands(app.bot)
            except: pass
        else:
            try: await asyncio.sleep(0.5)
            except: pass
            try: await setup_bot_commands(app.bot)
            except: pass
        return app
    except Exception as e:
        logging.error(f"Failed to start ...{token[-5:]}: {e}")
        if token in running_bots: del running_bots[token]
        return None

async def watchdog_bots():
    while True:
        try:
            await asyncio.sleep(10)
            for token in list(data.get("active_tokens", [])):
                app = running_bots.get(token)
                if app is None:
                    logging.warning(f"Bot ...{token[-5:]} dead — restarting...")
                    try: await build_and_start_bot(token)
                    except: pass
                elif app.updater and not app.updater.running:
                    logging.warning(f"Bot ...{token[-5:]} polling stopped — restarting...")
                    try:
                        await app.updater.stop()
                        await app.updater.start_polling(drop_pending_updates=True,
                            allowed_updates=["message", "callback_query", "chat_member", "my_chat_member"],
                            poll_interval=0.3, timeout=30, read_timeout=30, write_timeout=30, connect_timeout=10, pool_timeout=10)
                    except:
                        try: await app.stop(); await app.shutdown()
                        except: pass
                        if token in running_bots: del running_bots[token]
                        try: await build_and_start_bot(token)
                        except: pass
        except asyncio.CancelledError: break
        except: pass

async def setup_bot_commands(bot):
    commands = [
        BotCommand("play", "Play music"), BotCommand("spam", "Text spam"),
        BotCommand("superspam", "Super fast spam"), BotCommand("picspam", "Pic spam"),
        BotCommand("nc", "Name change loop"), BotCommand("reply", "Reply spam"),
        BotCommand("stop", "Stop all loops"), BotCommand("ban", "Ban user"),
        BotCommand("kick", "Kick user"), BotCommand("mute", "Mute user"),
        BotCommand("unmute", "Unmute user"), BotCommand("promote", "Promote user"),
        BotCommand("demote", "Demote user"), BotCommand("pin", "Pin message"),
        BotCommand("purge", "Purge messages"), BotCommand("tagall", "Tag everyone"),
        BotCommand("admins", "List admins"), BotCommand("react", "React to user"),
        BotCommand("stopreact", "Stop reaction"), BotCommand("globalreact", "Global react"),
        BotCommand("dmute", "Delete user msgs"), BotCommand("dunmute", "Undmute user"),
        BotCommand("id", "Get ID"), BotCommand("ping", "Bot latency"),
        BotCommand("help", "Help menu"), BotCommand("addbot", "Add bot"),
        BotCommand("bots", "List bots"), BotCommand("status", "Bot status"),
    ]
    try: await bot.set_my_commands(commands)
    except: pass

# ========================================================================
#  COMMANDS
# ========================================================================

async def cmd_start(update, context):
    await update.message.reply_text(f"**Welcome to {BOT_NAME}!**\n\nType `/help` for commands.\n\n{POWERED_BY}", parse_mode="Markdown")

async def cmd_help(update, context):
    text = f"**{BOT_NAME} — Commands**\n\n"
    text += "**Music:** `/play <song>`\n"
    text += "**Spam:** `/spam <text>` `/superspam <text>` `/picspam [query]` `/nc` `/reply <text>` `/stop`\n"
    text += "**Group Mgmt (group admins):** `/ban` `/kick` `/mute` `/unmute` `/promote` `/demote` `/pin` `/purge` `/tagall` `/admins`\n"
    text += "**React:** `/react [emoji]` `/stopreact` `/globalreact @user [emoji]` `/stopglobalreact @user`\n"
    text += "**Dmute:** `/dmute` (reply) — delete every message from user. `/dunmute` to stop.\n"
    text += "**Core (owner):** `/ping` `/id` `/status` `/logs` `/addbot <token>` `/bots`\n\n"
    text += f"{POWERED_BY}"
    await update.message.reply_text(text, parse_mode="Markdown")

async def cmd_ping(update, context):
    s = datetime.now(timezone.utc)
    msg = await update.message.reply_text("Pong!")
    latency = (datetime.now(timezone.utc) - s).total_seconds() * 1000
    await msg.edit_text(f"Pong! `{latency:.0f}ms`\n\n{POWERED_BY}", parse_mode="Markdown")

async def cmd_id(update, context):
    await update.message.reply_text(f"Chat ID: `{update.effective_chat.id}`\nYour ID: `{update.effective_user.id}`\n\n{POWERED_BY}", parse_mode="Markdown")

async def cmd_status(update, context):
    uptime = str(datetime.now(timezone.utc) - start_time).split('.')[0]
    await update.message.reply_text(
        f"**Bot Status**\n\nUptime: `{uptime}`\nGroups: `{len(data.get('all_chats', []))}`\nBots: `{len(running_bots)}`\n\n{POWERED_BY}",
        parse_mode="Markdown")

async def cmd_logs(update, context):
    n = int(context.args[0]) if context.args and context.args[0].isdigit() else 20
    logs = log_buffer[-n:] if log_buffer else ["No logs yet."]
    await update.message.reply_text(f"```\n{chr(10).join(logs[-n:])}\n```\n\n{POWERED_BY}", parse_mode="Markdown")

async def cmd_addbot(update, context, args):
    if not is_admin(update.effective_user.id): await reply_not_allowed(update); return
    if not args: await update.message.reply_text("Usage: `/addbot <token>`", parse_mode="Markdown"); return
    new_token = args[0].strip()
    if ":" not in new_token or not new_token.split(":")[0].isdigit():
        await update.message.reply_text("Invalid token format."); return
    if new_token not in data["active_tokens"]:
        data["active_tokens"].append(new_token); force_save(data); save_tokens_to_file()
    app = await build_and_start_bot(new_token)
    if app:
        try:
            info = await app.bot.get_me()
            await update.message.reply_text(f"Bot started: {info.first_name} (@{info.username})\n\n{POWERED_BY}")
        except:
            await update.message.reply_text(f"Bot started! ...{new_token[-5:]}\n\n{POWERED_BY}")
    else:
        await update.message.reply_text("Failed to start bot.")
        if new_token in data["active_tokens"]: data["active_tokens"].remove(new_token); force_save(data)

async def cmd_bots(update, context):
    await update.message.reply_text(f"Running bots: `{len(running_bots)}`\nSaved tokens: `{len(data['active_tokens'])}`\n\n{POWERED_BY}", parse_mode="Markdown")

async def cmd_restartbots(update, context):
    if not is_admin(update.effective_user.id): await reply_not_allowed(update); return
    started = 0
    for token in data["active_tokens"]:
        if token not in running_bots:
            app = await build_and_start_bot(token)
            if app: started += 1
    await update.message.reply_text(f"Started {started} bots. Total: {len(running_bots)}")

async def cmd_ban(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/ban @username`"); return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, user.id)
        await update.message.reply_text(f"Banned {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_kick(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/kick @username`"); return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, user.id)
        await asyncio.sleep(0.3)
        await context.bot.unban_chat_member(update.effective_chat.id, user.id)
        await update.message.reply_text(f"Kicked {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_mute(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/mute @username`"); return
    try:
        await context.bot.restrict_chat_member(update.effective_chat.id, user.id, ChatPermissions(can_send_messages=False))
        await update.message.reply_text(f"Muted {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_unmute(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/unmute @username`"); return
    try:
        await context.bot.restrict_chat_member(update.effective_chat.id, user.id,
            ChatPermissions(can_send_messages=True, can_send_media_messages=True, can_send_other_messages=True, can_add_web_page_previews=True))
        await update.message.reply_text(f"Unmuted {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_promote(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/promote @username`"); return
    try:
        await context.bot.promote_chat_member(update.effective_chat.id, user.id,
            can_change_info=True, can_post_messages=True, can_edit_messages=True, can_delete_messages=True,
            can_invite_users=True, can_restrict_members=True, can_pin_messages=True, can_promote_members=True)
        await update.message.reply_text(f"Promoted {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_demote(update, context, args):
    user = await resolve_user(update, context, args)
    if not user: await update.message.reply_text("Reply to user or use `/demote @username`"); return
    try:
        await context.bot.promote_chat_member(update.effective_chat.id, user.id,
            can_change_info=False, can_post_messages=False, can_edit_messages=False, can_delete_messages=False,
            can_invite_users=False, can_restrict_members=False, can_pin_messages=False, can_promote_members=False)
        await update.message.reply_text(f"Demoted {user.first_name}.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_pin(update, context):
    if not update.message.reply_to_message: await update.message.reply_text("Reply to a message to pin."); return
    try:
        await context.bot.pin_chat_message(update.effective_chat.id, update.message.reply_to_message.message_id)
        await update.message.reply_text(f"Pinned.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_purge(update, context):
    if not update.message.reply_to_message: await update.message.reply_text("Reply to a message to purge from."); return
    chat_id = update.effective_chat.id
    msg_id = update.message.reply_to_message.message_id
    deleted = 0
    try:
        for i in range(msg_id, update.message.message_id):
            try: await context.bot.delete_message(chat_id, i); deleted += 1
            except: pass
        try: await update.message.delete()
        except: pass
        await update.message.reply_text(f"Purged {deleted} messages.\n\n{POWERED_BY}")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_tagall(update, context):
    chat_id = update.effective_chat.id
    try:
        admins = await context.bot.get_chat_administrators(chat_id)
        mentions = " ".join([f"[{a.user.first_name}](tg://user?id={a.user.id})" for a in admins[:10]])
        await update.message.reply_text(f"📢 {mentions}\n\n{POWERED_BY}", parse_mode="Markdown")
    except Exception as e: await update.message.reply_text(f"Failed: {e}")

async def cmd_admins(update, context):
    try:
        admins = await context.bot.get_chat_administrators(update.effective_chat.id)
        text = f"**Admins ({len(admins)}):**\n\n"
        for a in admins:
            status = "Owner" if a.status == "creator" else "Admin"
            name = a.user.first_name or "?"
            text += f"• {status} {name}\n"
        text += f"\n{POWERED_BY}"
        await update.message.reply_text(text, parse_mode="Markdown")
    except: pass

# ========================================================================
#  SPAM COMMANDS
# ========================================================================

async def cmd_spam(update, context, args):
    if not args: await update.message.reply_text("Usage: `/spam <text>`", parse_mode="Markdown"); return
    await start_spam(update.effective_chat.id, " ".join(args))
    await update.message.reply_text("Spam started. `/stop` to stop.")

async def cmd_superspam(update, context, args):
    if not args: await update.message.reply_text("Usage: `/superspam <text>`", parse_mode="Markdown"); return
    count = int(args[0]) if args[0].isdigit() else None
    text = " ".join(args[1:]) if count else " ".join(args)
    await start_super_spam(update.effective_chat.id, text, count)
    await update.message.reply_text(f"Super spam started. `/stop` to stop.")

async def cmd_picspam(update, context, args):
    query = None
    photo_file_id = None
    if args and not args[0].isdigit(): query = " ".join(args)
    reply = update.message.reply_to_message
    if reply and reply.photo: photo_file_id = reply.photo[-1].file_id
    await start_picspam(update.effective_chat.id, query, photo_file_id)
    await update.message.reply_text("Pic spam started. `/stoppicspam` to stop.")

async def cmd_nc(update, context, args):
    base = " ".join(args) if args else None
    await start_nc(update.effective_chat.id, base)
    await update.message.reply_text("NC started. `/stopnc` to stop.")

async def cmd_reply(update, context, args):
    if not update.message.reply_to_message: await update.message.reply_text("Reply to a message."); return
    if not args: await update.message.reply_text("Usage: reply to message + `/reply <text>`", parse_mode="Markdown"); return
    await start_reply(update.effective_chat.id, update.message.reply_to_message.message_id, " ".join(args))
    await update.message.reply_text("Reply spam started. `/stopreply` to stop.")

async def cmd_stop(update, context):
    await stop_loop_in_chat(update.effective_chat.id)
    await update.message.reply_text("All loops stopped.")

# ========================================================================
#  CALLBACK + AUTO HANDLER
# ========================================================================

async def callback_handler(update, context):
    query = update.callback_query
    await query.answer()

async def auto_handler(update, context):
    if not update.message or not update.message.from_user: return
    if update.message.from_user.id == context.bot.id: return
    if is_message_too_old(update.message): return
    user_id = update.message.from_user.id
    chat_id = update.effective_chat.id
    message_id = update.message.message_id
    # Dmute
    if f"{chat_id}:{user_id}" in data.get("dmuted_users", {}):
        try: await context.bot.delete_message(chat_id, message_id); return
        except: pass
    # Reactions
    bots = get_all_bots()
    emoji = None
    key = f"{chat_id}:{user_id}"
    if key in data.get("local_reactions", {}): emoji = data["local_reactions"][key]
    elif str(user_id) in data.get("global_reactions", {}): emoji = data["global_reactions"][str(user_id)]
    if emoji and bots:
        tasks = [asyncio.wait_for(b.set_message_reaction(chat_id, message_id, reaction=[ReactionTypeEmoji(emoji=emoji)]), timeout=5) for b in bots]
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except: pass
    # Target reply
    reply_text = data.get("target_replies", {}).get(key)
    if reply_text and bots:
        tasks = [asyncio.wait_for(b.send_message(chat_id, reply_text, reply_to_message_id=message_id), timeout=5) for b in bots]
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except: pass

async def chat_member_update(update, context):
    pass

# ========================================================================
#  COMMAND DISPATCHER
# ========================================================================

async def command_handler(update, context):
    if not update.message or not update.message.text: return
    if is_message_too_old(update.message): return
    command, args = parse_command(update.message.text)
    if not command: return
    user_id = update.effective_user.id
    # V38 Auth:
    # - Public: /start, /play (music for everyone)
    # - Group admin (with proper rights): ban, kick, mute, unmute, promote, demote, pin, purge, tagall, admins, dmute, dunmute
    # - Owner/bot admin only: react, stopreact, globalreact, stopglobalreact, spam, nc, superspam, picspam, reply, core
    PUBLIC_COMMANDS = {"start", "play", "song"}
    GROUP_ADMIN_COMMANDS = {"ban","kick","mute","unmute","promote","demote","pin","purge","tagall","admins","dmute","dunmute"}
    OWNER_ONLY_COMMANDS = {"react","stopreact","globalreact","stopglobalreact","spam","superspam","picspam","nc","reply","stop","stopspam","stopnc","stopreply","stoppicspam","addbot","bots","restartbots","addadmin","removeadmin","status","logs","ping","id","help"}
    
    if command not in PUBLIC_COMMANDS:
        if command in GROUP_ADMIN_COMMANDS:
            # Group management — check if user has the RIGHT Telegram permission for this action
            if not await is_group_admin(update, context):
                await reply_not_allowed(update); return
            # V38: Check specific rights — don't let admins without promote_right use /promote etc.
            if not await has_required_rights(update, context, command):
                await update.message.reply_text("You don't have the required rights for this command.")
                return
        elif command in OWNER_ONLY_COMMANDS:
            # Owner/bot admin only
            if not is_admin(user_id):
                await reply_not_allowed(update); return
        else:
            # Unknown command — only owner/admin
            if not is_admin(user_id):
                await reply_not_allowed(update); return
    chat = update.effective_chat
    if chat and chat.type in ["group", "supergroup"] and chat.id not in data["all_chats"]:
        data["all_chats"].append(chat.id)
        asyncio.create_task(asyncio.to_thread(save_data, data))
    # Dispatch
    if command == "play" or command == "song": await cmd_play(update, context, args)
    elif command == "spam": await cmd_spam(update, context, args)
    elif command == "superspam": await cmd_superspam(update, context, args)
    elif command == "picspam": await cmd_picspam(update, context, args)
    elif command == "nc": await cmd_nc(update, context, args)
    elif command == "reply": await cmd_reply(update, context, args)
    elif command == "stop": await cmd_stop(update, context)
    elif command == "stopspam": await stop_loop_in_chat(update.effective_chat.id, "spam"); await update.message.reply_text("Spam stopped.")
    elif command == "stopnc": await stop_loop_in_chat(update.effective_chat.id, "nc"); await update.message.reply_text("NC stopped.")
    elif command == "stopreply": await stop_loop_in_chat(update.effective_chat.id, "reply"); await update.message.reply_text("Reply stopped.")
    elif command == "stoppicspam": await stop_loop_in_chat(update.effective_chat.id, "picspam"); await update.message.reply_text("Picspam stopped.")
    elif command == "ban": await cmd_ban(update, context, args)
    elif command == "kick": await cmd_kick(update, context, args)
    elif command == "mute": await cmd_mute(update, context, args)
    elif command == "unmute": await cmd_unmute(update, context, args)
    elif command == "promote": await cmd_promote(update, context, args)
    elif command == "demote": await cmd_demote(update, context, args)
    elif command == "pin": await cmd_pin(update, context)
    elif command == "purge": await cmd_purge(update, context)
    elif command == "tagall": await cmd_tagall(update, context)
    elif command == "admins": await cmd_admins(update, context)
    elif command == "react": await cmd_react(update, context, args)
    elif command == "stopreact": await cmd_stopreact(update, context, args)
    elif command == "globalreact": await cmd_globalreact(update, context, args)
    elif command == "stopglobalreact": await cmd_stopglobalreact(update, context, args)
    elif command == "dmute": await cmd_dmute(update, context, args)
    elif command == "dunmute": await cmd_dunmute(update, context, args)
    elif command == "ping": await cmd_ping(update, context)
    elif command == "id": await cmd_id(update, context)
    elif command == "help": await cmd_help(update, context)
    elif command == "start": await cmd_start(update, context)
    elif command == "status": await cmd_status(update, context)
    elif command == "logs": await cmd_logs(update, context)
    elif command == "addbot": await cmd_addbot(update, context, args)
    elif command == "bots": await cmd_bots(update, context)
    elif command == "restartbots": await cmd_restartbots(update, context)
    elif command == "addadmin":
        if update.effective_user.id != data["owner_id"]: await reply_not_allowed(update); return
        if args:
            try: data["admins"].append(int(args[0])); force_save(data); await update.message.reply_text("Admin added.")
            except: await update.message.reply_text("Invalid ID.")
    elif command == "removeadmin":
        if update.effective_user.id != data["owner_id"]: await reply_not_allowed(update); return
        if args:
            try: data["admins"].remove(int(args[0])); force_save(data); await update.message.reply_text("Admin removed.")
            except: await update.message.reply_text("Not found.")
    else:
        await update.message.reply_text("Unknown command. Use `/help`.")

# ========================================================================
#  MAIN
# ========================================================================

async def stop_all_bots():
    for token, app in list(running_bots.items()):
        try: await app.updater.stop(); await app.stop(); await app.shutdown()
        except: pass
    running_bots.clear()

async def main():
    asyncio.create_task(watchdog_bots())
    # Load tokens from file
    for token in load_tokens_from_file():
        if token not in data["active_tokens"]: data["active_tokens"].append(token)
    save_tokens_to_file()
    global start_time
    start_time = datetime.now(timezone.utc)
    # Start main bot
    primary_app = await build_and_start_bot(MAIN_TOKEN)
    if not primary_app:
        logging.critical("Main bot failed to start."); return
    # Start all other tokens concurrently
    other_tokens = [t for t in data["active_tokens"] if t != MAIN_TOKEN and t not in running_bots]
    if other_tokens:
        tasks = [build_and_start_bot(t) for t in other_tokens]
        await asyncio.gather(*tasks, return_exceptions=True)
    try:
        await primary_app.bot.send_message(OWNER_ID, f"**{BOT_NAME} READY!**\n\nMusic + Spam + Group Mgmt + Welcome\n\n{POWERED_BY}", parse_mode="Markdown")
    except: pass
    stop_event = asyncio.Event()
    try: await stop_event.wait()
    except KeyboardInterrupt: pass
    finally: await stop_all_bots()

if __name__ == "__main__":
    asyncio.run(main())
