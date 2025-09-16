import asyncio
import logging
import os
import tempfile
import time
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.enums import StickerFormat, StickerType
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputSticker,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender
from aiolimiter import AsyncLimiter
from PIL import Image
from tqdm.contrib.telegram import tqdm

token = os.getenv("BOT_TOKEN")
if not token:
    raise RuntimeError("BOT_TOKEN env var is required")

bot = Bot(token)
dp = Dispatcher()
rate_limit = AsyncLimiter(100, 60)

EMOJI_SIDE = 100


def _prepare_static_emoji_image(src: Path, dst: Path) -> None:
    img = Image.open(src).convert("RGBA")
    canvas = Image.new("RGBA", (EMOJI_SIDE, EMOJI_SIDE), (0, 0, 0, 0))
    w, h = img.size
    scale = min(EMOJI_SIDE / w, EMOJI_SIDE / h)
    resized = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    x = (EMOJI_SIDE - resized.width) // 2
    y = (EMOJI_SIDE - resized.height) // 2
    canvas.paste(resized, (x, y), resized)
    canvas.save(dst, format="WEBP", lossless=False, method=6)

    # if size more than 200KB, reduce quality to 50
    if dst.stat().st_size > 200 * 1024:
        logging.warning(f"Image {dst} is too large, reducing quality to 50")
        canvas.save(dst, format="WEBP", lossless=False, quality=50)
        logging.info(f"Reduced image {dst} size: {dst.stat().st_size / 1024:.2f} KB")


def _prepare_static_emoji_image_from_pil(img: Image.Image, dst: Path) -> None:
    img = img.convert("RGBA")
    canvas = Image.new("RGBA", (EMOJI_SIDE, EMOJI_SIDE), (0, 0, 0, 0))
    w, h = img.size
    scale = min(EMOJI_SIDE / w, EMOJI_SIDE / h)
    resized = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    x = (EMOJI_SIDE - resized.width) // 2
    y = (EMOJI_SIDE - resized.height) // 2
    canvas.paste(resized, (x, y), resized)
    canvas.save(dst, format="WEBP", lossless=False, method=6)

    # if size more than 200KB, reduce quality to 50
    if dst.stat().st_size > 200 * 1024:
        logging.warning(f"Image {dst} is too large, reducing quality to 50")
        canvas.save(dst, format="WEBP", lossless=False, quality=50)
        logging.info(f"Reduced image {dst} size: {dst.stat().st_size / 1024:.2f} KB")


def _slice_image_to_emojis(src: Path, out_dir: Path, grid_n: int = 8) -> list[Path]:
    out_paths: list[Path] = []
    base = Image.open(src).convert("RGBA")
    w, h = base.size
    for gy in range(grid_n):
        top = int(round(gy * h / grid_n))
        bottom = int(round((gy + 1) * h / grid_n))
        for gx in range(grid_n):
            left = int(round(gx * w / grid_n))
            right = int(round((gx + 1) * w / grid_n))
            tile = base.crop((left, top, right, bottom))
            dst = out_dir / f"emoji_{gy}_{gx}.webp"
            _prepare_static_emoji_image_from_pil(tile, dst)
            out_paths.append(dst)
    return out_paths


_pending_image_by_user: dict[int, str] = {}


def _choice_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 emoji", callback_data="mode:single"),
                InlineKeyboardButton(text="8x8 grid", callback_data="mode:grid"),
            ]
        ]
    )
    return kb


@dp.message(Command("start"))
async def on_start(message: Message) -> None:
    await message.answer("Send me an image, then choose how to create the set.\n\nSource Code: https://github.com/dantetemplar/emoji-bot")


async def create_set_from_file_id_single(
    message: Message, owner_user_id: int, owner_full_name: str, file_id: str
) -> None:
    me = await bot.get_me()
    bot_username = me.username or "emoji_bot"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tg_file = await bot.get_file(file_id)
        src_path = tmp / "source"
        dst_path = tmp / "emoji.webp"
        await bot.download(tg_file, src_path)
        _prepare_static_emoji_image(src_path, dst_path)
        logging.info(f"Image dimensions: {Image.open(dst_path).size}")
        logging.info(f"Image size: {dst_path.stat().st_size / 1024:.2f} KB")

        uploaded = await bot.upload_sticker_file(
            user_id=owner_user_id,
            sticker=FSInputFile(dst_path),
            sticker_format=StickerFormat.STATIC,
        )
        set_name = f"emoji_{owner_user_id}_{int(time.time())}_by_{bot_username}"
        title = f"Emoji from {owner_full_name}".strip()
        sticker = InputSticker(
            sticker=uploaded.file_id,
            format=StickerFormat.STATIC,
            emoji_list=["🧩"],
        )
        ok = await bot.create_new_sticker_set(
            user_id=owner_user_id,
            name=set_name,
            title=title,
            stickers=[sticker],
            sticker_format=StickerFormat.STATIC,
            sticker_type=StickerType.CUSTOM_EMOJI,
        )
        if ok:
            await message.answer(f"Created: https://t.me/addemoji/{set_name}")
        else:
            await message.answer("Failed to create emoji set.")


async def create_set_from_file_id_grid(
    message: Message, owner_user_id: int, owner_full_name: str, file_id: str, grid_n: int = 8
) -> None:
    me = await bot.get_me()
    bot_username = me.username or "emoji_bot"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tg_file = await bot.get_file(file_id)
        src_path = tmp / "source"
        await bot.download(tg_file, src_path)

        tiles_dir = tmp / "tiles"
        tiles_dir.mkdir(parents=True, exist_ok=True)
        tile_paths = _slice_image_to_emojis(src_path, tiles_dir, grid_n=grid_n)

        sem = asyncio.Semaphore(8)

        pbar = tqdm(
            total=len(tile_paths),
            unit="tile",
            token=token,
            chat_id=message.chat.id,
        )

        async def upload_tile(index: int, tile: Path) -> str:
            logging.info(f"Tile {index} dimensions: {Image.open(tile).size}")
            logging.info(f"Tile {index} size: {tile.stat().st_size / 1024:.2f} KB")
            async with rate_limit:
                async with sem:
                    try:
                        uploaded = await bot.upload_sticker_file(
                            user_id=owner_user_id, sticker=FSInputFile(tile), sticker_format=StickerFormat.STATIC
                        )
                    except TelegramRetryAfter as e:
                        logging.warning(f"Tile {index} upload failed, retrying in {e.retry_after} seconds")
                        await asyncio.sleep(e.retry_after)
                        uploaded = await bot.upload_sticker_file(
                            user_id=owner_user_id, sticker=FSInputFile(tile), sticker_format=StickerFormat.STATIC
                        )

            pbar.update(1)
            return uploaded.file_id

        tasks = [asyncio.create_task(upload_tile(i, p)) for i, p in enumerate(tile_paths)]
        uploaded_ids: list[str] = [*(await asyncio.gather(*tasks))]

        set_name = f"emoji_grid_{grid_n}x{grid_n}_{owner_user_id}_{int(time.time())}_by_{bot_username}"
        title = f"{grid_n}x{grid_n} from {owner_full_name}".strip()
        stickers = [
            InputSticker(
                sticker=uploaded_id,
                format=StickerFormat.STATIC,
                emoji_list=["🧩"],
            )
            for uploaded_id in uploaded_ids
        ]
        ok = await bot.create_new_sticker_set(
            user_id=owner_user_id,
            name=set_name,
            title=title,
            stickers=stickers[:50],
            sticker_format=StickerFormat.STATIC,
            sticker_type=StickerType.CUSTOM_EMOJI,
        )
        if not ok:
            await message.answer("Failed to create emoji set.")
            return

        for sticker in stickers[50:]:
            async with rate_limit:
                async with sem:
                    await bot.add_sticker_to_set(
                        user_id=owner_user_id,
                        name=set_name,
                        sticker=sticker,
                    )

        await message.answer(f"Created: https://t.me/addemoji/{set_name}")


@dp.message(F.photo)
async def on_photo(message: Message) -> None:
    _pending_image_by_user[message.from_user.id] = message.photo[-1].file_id
    await message.answer("Choose:", reply_markup=_choice_keyboard())


@dp.message(F.document)
async def on_document(message: Message) -> None:
    mime = message.document.mime_type or ""
    if not mime.startswith("image/"):
        await message.answer("Please send an image file or a photo.")
        return
    _pending_image_by_user[message.from_user.id] = message.document.file_id
    await message.answer("Choose:", reply_markup=_choice_keyboard())


@dp.callback_query(F.data.startswith("mode:"))
async def on_mode_choice(callback: CallbackQuery) -> None:
    async with ChatActionSender.typing(bot=bot, chat_id=callback.message.chat.id):
        user_id = callback.from_user.id
        file_id = _pending_image_by_user.get(user_id)
        if not file_id:
            await callback.message.answer("No image pending. Send me an image first.")
            await callback.answer()
            return
        mode = callback.data.split(":", 1)[1]
        await callback.answer()
        try:
            if mode == "single":
                await create_set_from_file_id_single(
                    callback.message,
                    owner_user_id=callback.from_user.id,
                    owner_full_name=callback.from_user.full_name or (callback.from_user.username or "user"),
                    file_id=file_id,
                )
            elif mode == "grid":
                await create_set_from_file_id_grid(
                    callback.message,
                    owner_user_id=callback.from_user.id,
                    owner_full_name=callback.from_user.full_name or (callback.from_user.username or "user"),
                    file_id=file_id,
                    grid_n=8,
                )
            else:
                await callback.message.answer("Unknown option.")
        finally:
            _pending_image_by_user.pop(user_id, None)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
