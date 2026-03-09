import asyncio
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

DATA_FILE = Path("scores.json")

# ── persistence helpers ──────────────────────────────────────────────


def load_data() -> dict:
    """Return {"scores": {chat: {user: score}}, "last_gambler": {chat: user}}."""
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text())
    return {"scores": {}, "last_gambler": {}}


def save_data(data: dict) -> None:
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


# ── handlers ─────────────────────────────────────────────────────────


async def handle_dice(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Process every dice/casino message in the chat."""
    msg = update.effective_message
    if msg is None or msg.dice is None:
        return

    # We only care about the slot-machine (casino) emoji 🎰
    if msg.dice.emoji != "🎰":
        return

    user = msg.from_user
    if user is None:
        return

    chat_id = str(msg.chat_id)
    user_id = str(user.id)
    user_name = user.full_name

    data = load_data()
    scores = data.setdefault("scores", {})
    last_gambler = data.setdefault("last_gambler", {})

    chat_scores = scores.setdefault(chat_id, {})
    old_score = chat_scores.get(user_id, 0)

    delta = 0
    reasons: list[str] = []

    # Rule 1: 777 → +1  (dice value 64 = jackpot for 🎰)
    if msg.dice.value == 64:
        delta += 1
        reasons.append("🎰 jackpot 777! (+1)")

    # Rule 2: same user gambles twice in a row → −1
    if last_gambler.get(chat_id) == user_id:
        delta -= 1
        reasons.append("🔄 consecutive gamble (−1)")

    # Update last gambler
    last_gambler[chat_id] = user_id

    new_score = old_score + delta
    chat_scores[user_id] = new_score
    save_data(data)

    if delta != 0:
        lines = "\n".join(reasons)
        await msg.reply_text(f"{user_name}:\n{lines}\nScore: {old_score} → {new_score}")


async def cmd_score(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the caller's score (or everyone's with /scores)."""
    msg = update.effective_message
    if msg is None:
        return

    chat_id = str(msg.chat_id)
    data = load_data()
    chat_scores = data.get("scores", {}).get(chat_id, {})

    if not chat_scores:
        await msg.reply_text("No scores recorded yet. Start gambling! 🎰")
        return

    user = msg.from_user
    if user is None:
        return

    user_id = str(user.id)
    score = chat_scores.get(user_id, 0)
    await msg.reply_text(f"{user.full_name}, your score is {score}")


async def cmd_scores(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Leaderboard for the current chat."""
    msg = update.effective_message
    if msg is None:
        return

    chat_id = str(msg.chat_id)
    data = load_data()
    chat_scores: dict[str, int] = data.get("scores", {}).get(chat_id, {})

    if not chat_scores:
        await msg.reply_text("No scores recorded yet. Start gambling! 🎰")
        return

    # Resolve names by fetching chat members (best-effort)
    lines: list[str] = []
    sorted_scores = sorted(chat_scores.items(), key=lambda kv: kv[1], reverse=True)
    for rank, (uid, score) in enumerate(sorted_scores, start=1):
        try:
            member = await ctx.bot.get_chat_member(int(chat_id), int(uid))
            name = member.user.full_name
        except Exception:
            name = f"User {uid}"
        lines.append(f"{rank}. {name}: {score}")

    await msg.reply_text("🏆 Leaderboard:\n" + "\n".join(lines))


async def cmd_reset(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Reset all scores in this chat (admin only)."""
    msg = update.effective_message
    if msg is None or msg.from_user is None:
        return

    # Allow in private chats; in groups require admin privileges
    if msg.chat.type != "private":
        member = await ctx.bot.get_chat_member(msg.chat_id, msg.from_user.id)
        if member.status not in ("administrator", "creator"):
            await msg.reply_text("Only admins can reset scores.")
            return

    chat_id = str(msg.chat_id)
    data = load_data()
    data.get("scores", {}).pop(chat_id, None)
    data.get("last_gambler", {}).pop(chat_id, None)
    save_data(data)
    await msg.reply_text("Scores have been reset! 🗑️")


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🎰 *Casino Score Bot*\n\n"
        "*Rules:*\n"
        "• Hit 777 → \\+1 point\n"
        "• Gamble twice in a row → \\-1 point\n\n"
        "*Commands:*\n"
        "/score – your score\n"
        "/scores – leaderboard\n"
        "/reset – reset scores \\(admin only\\)\n"
        "/help – this message",
        parse_mode="MarkdownV2",
    )


# ── main ─────────────────────────────────────────────────────────────


def main() -> None:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN environment variable first.")

    # Python 3.14 no longer auto-creates an event loop;
    # create one explicitly so run_polling() can find it.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    request = HTTPXRequest(connect_timeout=20.0, read_timeout=30.0)
    app = Application.builder().token(token).request(request).build()

    app.add_handler(CommandHandler("start", cmd_help))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("score", cmd_score))
    app.add_handler(CommandHandler("scores", cmd_scores))
    app.add_handler(CommandHandler("reset", cmd_reset))

    # Catch every dice message (the filter matches 🎰 🎲 🎯 🏀 ⚽ 🎳)
    app.add_handler(MessageHandler(filters.Dice.ALL, handle_dice))

    logger.info("Bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
