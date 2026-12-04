import os
import io
import zipfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from bs4 import BeautifulSoup
import ebooklib
from ebooklib import epub
from deep_translator import GoogleTranslator
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# Apna Bot Token yahan dalein
BOT_TOKEN = "9180071257:AAGtZd6UOVd2RS1AD7ETETdLBoeguQqr_Sc"

# 20 MB Limit (Bytes mein)
MAX_FILE_SIZE = 20 * 1024 * 1024
# 950 KB Split Limit (Bytes mein)
SPLIT_SIZE_BYTES = 950 * 1024

# User settings aur temporary file data store karne ke liye
user_defaults = {}
pending_files = {}


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass


def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# 1. EPUB se clean text nikalne ka function
def extract_text_from_epub(epub_bytes: bytes) -> str:
    temp_path = "temp_book.epub"
    with open(temp_path, "wb") as f:
        f.write(epub_bytes)

    book = epub.read_epub(temp_path)
    chapters = []

    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            soup = BeautifulSoup(item.get_content(), "html.parser")
            text = soup.get_text(separator="\n")
            # Extra khali lines hatane ke liye
            clean_lines = [line.strip() for line in text.splitlines() if line.strip()]
            if clean_lines:
                chapters.append("\n".join(clean_lines))

    if os.path.exists(temp_path):
        os.remove(temp_path)

    return "\n\n".join(chapters)


# 2. Text ko 950 KB ke parts mein split karne ka function (line break safe)
def split_text_by_size(text: str, max_bytes: int = SPLIT_SIZE_BYTES) -> list[str]:
    lines = text.splitlines(keepends=True)
    parts = []
    current_chunk = []
    current_size = 0

    for line in lines:
        line_bytes = len(line.encode("utf-8"))
        if current_size + line_bytes > max_bytes and current_chunk:
            parts.append("".join(current_chunk))
            current_chunk = [line]
            current_size = line_bytes
        else:
            current_chunk.append(line)
            current_size += line_bytes

    if current_chunk:
        parts.append("".join(current_chunk))

    return parts


# 3. Text ko 4500 chars ke chunks mein translate karne ka function
def translate_large_text(text: str, target_lang: str = "hi") -> str:
    translator = GoogleTranslator(source="auto", target=target_lang)
    chunk_size = 4500
    translated_parts = []

    for i in range(0, len(text), chunk_size):
        chunk = text[i : i + chunk_size]
        if chunk.strip():
            try:
                res = translator.translate(chunk)
                translated_parts.append(res if res else chunk)
            except Exception:
                translated_parts.append(chunk)

    return "\n".join(translated_parts)


# 4. Screenshot jaisa Inline Keyboard banane ka function
def build_options_keyboard(user_id: int) -> InlineKeyboardMarkup:
    prefs = user_defaults.get(user_id, {"format": "TXT", "split": False})
    fmt = prefs["format"]
    split_on = prefs["split"]

    fmt_same = "• 📄 Same as input" if fmt == "SAME" else "📄 Same as input"
    fmt_txt = "• TXT" if fmt == "TXT" else "TXT"

    split_no = "• ✂️ No split" if not split_on else "✂️ No split"
    split_950 = "• ✂️ 950 KB" if split_on else "✂️ 950 KB"

    keyboard = [
        [InlineKeyboardButton(fmt_same, callback_data="opt_fmt_SAME")],
        [InlineKeyboardButton(fmt_txt, callback_data="opt_fmt_TXT")],
        [
            InlineKeyboardButton(split_no, callback_data="opt_split_False"),
            InlineKeyboardButton(split_950, callback_data="opt_split_True"),
        ],
        [InlineKeyboardButton("🚀 Start translation", callback_data="opt_start")],
        [
            InlineKeyboardButton("Save as default", callback_data="opt_save_default"),
            InlineKeyboardButton("Cancel", callback_data="opt_cancel"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def build_options_text(file_info: dict, user_id: int) -> str:
    prefs = user_defaults.get(user_id, {"format": "TXT", "split": False})
    fmt_label = "TXT (Convert)" if prefs["format"] == "TXT" else "Same as input"
    split_label = "950 KB parts" if prefs["split"] else "no split"

    return (
        f"⚙️ **Output options**\n\n"
        f"📄 `{file_info['file_name']}`\n"
        f"📦 Size: {file_info['size_kb']} KB | 🌐 → 🇮🇳 Hindi\n\n"
        f"📥 **Format:** {fmt_label}\n"
        f"✂️ **Split:** {split_label}\n\n"
        f"👇 Options select karein aur **Start translation** dabayein:"
    )


# Document receive handler (20 MB tak .txt aur .epub)
async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    user_id = update.effective_user.id
    file_name = doc.file_name or "file.txt"
    ext = os.path.splitext(file_name)[1].lower()

    if ext not in [".txt", ".epub"]:
        await update.message.reply_text("❌ Sirf `.txt` aur `.epub` files supported hain.")
        return

    if doc.file_size > MAX_FILE_SIZE:
        await update.message.reply_text("❌ File 20 MB se badi hai. Kripya 20 MB tak ki file bhejein.")
        return

    if user_id not in user_defaults:
        user_defaults[user_id] = {"format": "TXT", "split": False}

    size_kb = round(doc.file_size / 1024, 1)
    pending_files[user_id] = {
        "file_id": doc.file_id,
        "file_name": file_name,
        "ext": ext,
        "size_kb": size_kb,
    }

    await update.message.reply_text(
        build_options_text(pending_files[user_id], user_id),
        reply_markup=build_options_keyboard(user_id),
        parse_mode="Markdown",
    )


# Button click handler
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    if user_id not in pending_files:
        await query.edit_message_text("⚠️ Session expire ho gaya hai, file dobara bhejein.")
        return

    prefs = user_defaults.setdefault(user_id, {"format": "TXT", "split": False})
    file_info = pending_files[user_id]

    if data == "opt_fmt_SAME":
        prefs["format"] = "SAME"
        await query.edit_message_text(
            build_options_text(file_info, user_id),
            reply_markup=build_options_keyboard(user_id),
            parse_mode="Markdown",
        )

    elif data == "opt_fmt_TXT":
        prefs["format"] = "TXT"
        await query.edit_message_text(
            build_options_text(file_info, user_id),
            reply_markup=build_options_keyboard(user_id),
            parse_mode="Markdown",
        )

    elif data == "opt_split_False":
        prefs["split"] = False
        await query.edit_message_text(
            build_options_text(file_info, user_id),
            reply_markup=build_options_keyboard(user_id),
            parse_mode="Markdown",
        )

    elif data == "opt_split_True":
        prefs["split"] = True
        await query.edit_message_text(
            build_options_text(file_info, user_id),
            reply_markup=build_options_keyboard(user_id),
            parse_mode="Markdown",
        )

    elif data == "opt_save_default":
        await query.answer("✅ Settings default ke roop mein save ho gayi!", show_alert=True)

    elif data == "opt_cancel":
        pending_files.pop(user_id, None)
        await query.edit_message_text("❌ Process cancel kar diya gaya.")

    elif data == "opt_start":
        await query.edit_message_text("⏳ File download aur process ho rahi hai, kripya intezar karein...")

        tg_file = await context.bot.get_file(file_info["file_id"])
        file_bytes = await tg_file.download_as_bytearray()

        # Step 1: EPUB to TXT extraction ya TXT decode
        if file_info["ext"] == ".epub":
            raw_text = extract_text_from_epub(bytes(file_bytes))
        else:
            raw_text = bytes(file_bytes).decode("utf-8", errors="ignore")

        if not raw_text.strip():
            await query.edit_message_text("❌ File mein koi readable text nahi mila.")
            return

        # Step 2: Translate Text
        await query.edit_message_text("🌐 Translation chal raha hai...")
        translated_text = translate_large_text(raw_text, target_lang="hi")

        base_name = os.path.splitext(file_info["file_name"])[0]

        # Step 3: Split 950 KB agar enabled hai
        if prefs["split"]:
            parts = split_text_by_size(translated_text, SPLIT_SIZE_BYTES)
            await query.edit_message_text(f"✅ Complete! Kul {len(parts)} parts (max 950 KB) bheje ja rahe hain:")

            for idx, part_content in enumerate(parts, start=1):
                part_bytes = io.BytesIO(part_content.encode("utf-8"))
                part_bytes.name = f"{base_name}_Hindi_part{idx}.txt"
                await context.bot.send_document(chat_id=user_id, document=part_bytes)
        else:
            out_bytes = io.BytesIO(translated_text.encode("utf-8"))
            out_bytes.name = f"{base_name}_Hindi.txt"
            await query.edit_message_text("✅ Translation complete!")
            await context.bot.send_document(chat_id=user_id, document=out_bytes)

        pending_files.pop(user_id, None)


def main():
    start_health_server()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CallbackQueryHandler(handle_callback))
    print("Bot chal raha hai...")
    app.run_polling()


if __name__ == "__main__":
    main()
    
