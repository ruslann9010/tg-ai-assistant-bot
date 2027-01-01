import io
import logging

from typing import Optional
from services.database_db import DatabaseService

from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton

from aiogram import Router, types, F
from aiogram.filters import CommandStart, Command
from aiogram.utils.chat_action import ChatActionSender
from aiogram.enums import ChatAction
from services.ai_service import AIService
from redis.asyncio import Redis, RedisError



RATE_LIMIT_SECONDS = 3
router = Router()

async def process_ai_request(
        message: types.Message,
        prompt: str, 
        db_service: DatabaseService, 
        ai_service: AIService, 
        file_id: Optional[str] = None
    ):
    """Save user prompt, fetch context, generate AI response, and reply to the user.

    Stores the incoming prompt in the database, retrieves recent conversation
    history, sends the context (and optional image attachment) to AIService
    while displaying a typing indicator, saves the reply, and sends it to chat.

    :param message: Incoming Telegram message object.
    :param prompt: Text prompt to save and send to the AI model.
    :param db_service: Database service for storing and retrieving chat history.
    :param ai_service: Service instance for interacting with the GigaChat API.
    :param file_id: Optional file identifier in GigaChat storage for image analysis.
    """
     
    if not message.from_user:
        return
    user_id = message.from_user.id
    await db_service.save_message(user_id, "user", prompt)
    context = await db_service.get_context(user_id=user_id, limit=10)
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id): # type: ignore
        response = await ai_service.get_response(context, file_id=file_id)
        await db_service.save_message(user_id, "assistant", response)
        await message.answer(response)


async def is_rate_limited(
        message: types.Message, 
        redis_client: Redis, 
        cooldown: int = RATE_LIMIT_SECONDS) -> bool:
    """Check if the user has exceeded the message rate limit using Redis.

    Attempts to set a temporary key in Redis for the user. If the key already
    exists, notifies the user about the remaining cooldown time and blocks
    further processing. Fails open if Redis is unavailable.

    :param message: Incoming Telegram message object.
    :param redis_client: Asynchronous Redis client instance.
    :param cooldown: Cooldown duration in seconds between requests.
    :return: True if the user is rate-limited, False otherwise.
    """

    if not message.from_user: 
            return False
        
    rate_key = f"rate_limit:{message.from_user.id}"
    try:
        is_allowed = await redis_client.set(rate_key, "1", ex=cooldown, nx=True)
        if not is_allowed:
            ttl = await redis_client.ttl(rate_key)
            await message.answer(f"Подождите {ttl if ttl > 0 else 1} сек. перед следующим запросом.")
            return True
    except RedisError as ex:
        logging.error(f"Ошибка: {ex}")
        return False
    return False


@router.message(F.photo)
async def handle_upload_photo_message(
    message: types.Message, 
    ai_service: AIService, 
    redis_client: Redis, 
    db_service):
    """Handle incoming Telegram messages containing photos.

    Checks the user's rate limit, downloads the highest-resolution image into
    an in-memory buffer, uploads it to GigaChat storage, and delegates context
    handling and AI response generation to process_ai_request.

    :param message: Incoming Telegram message object with a photo attachment.
    :param ai_service: Service instance for interacting with the GigaChat API.
    :param redis_client: Asynchronous Redis client used for rate limiting.
    :param db_service: Database service for storing and retrieving chat history.
    """
    
    if await is_rate_limited(message, redis_client):
        return
    buffer = io.BytesIO()
    promt = message.caption or None
    await message.bot.download(message.photo[-1], destination=buffer) # type: ignore
    image_bytes = buffer.getvalue()
    file_id_ = await ai_service.upload_image_photo(image_photo=image_bytes)
    await process_ai_request(message, f"[Изображение] {promt}", db_service, ai_service, file_id=file_id_)


@router.message(CommandStart())
async def cmd_start(message: types.Message, **kwargs):
    """Handles the /start command.

    Greets the user safely.
    """

    reply_markup = get_ai_buttons()
    user_name = message.from_user.first_name if message.from_user else "polzovatel"
    await message.answer(f"Привет, {user_name}! Бот успешно запущен!",
                        reply_markup=reply_markup)


@router.message(Command("clear"))
async def cmd_clear(message: types.Message, db_service):
    """Handles the /clear command to reset the user's conversation memory.

    Verifies the existence of the user object, purges their entire chat 
    history from the persistence layer via DatabaseService, and dispatches 
    a confirmation message to notify the user that their context has been reset.

    Args:
        message (types.Message): The inbound Telegram message object instance.
        db_service (DatabaseService): The dependency-injected database 
            service wrapper.
    """

    if not message.from_user:
        return
    await db_service.clear_context(message.from_user.id)
    await message.answer("🧹 History of our dialogue has been successfully cleared! We can start with a clean slate.")


@router.message()
async def handle_user_message(
    message: types.Message,
    ai_service: AIService, 
    redis_client: Redis, 
    db_service):
    """Handle incoming Telegram text messages.

    Validates that the message contains text, checks the user's rate limit,
    and delegates database storage and AI response generation to process_ai_request.

    :param message: Incoming Telegram message object containing text.
    :param ai_service: Service instance for interacting with the GigaChat API.
    :param redis_client: Asynchronous Redis client used for rate limiting.
    :param db_service: Database service for storing and retrieving chat history.
    """

    if not message.text or not message.from_user: 
        return
    if await is_rate_limited(message, redis_client):
        return
    await process_ai_request(message, message.text, db_service, ai_service)


def get_ai_buttons():
    """Create an inline keyboard with a 'Start' button.

    :return: InlineKeyboardMarkup object containing the 'Start' button.
    """
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(text="Start", callback_data="press_start" )
    )
    return builder.as_markup()


@router.callback_query(lambda c: c.data == "press_start")
async def process_press_start(
    callback: types.CallbackQuery, 
    ai_service: AIService, 
    redis_client: Redis,
    db_service):
    """Handle the 'press_start' inline button callback query.

    Attempts to retrieve a cached greeting message from Redis. If no cache is
    found, generates a new greeting via AIService, caches it for one hour,
    sends it to the user, and saves the assistant's message to the database.

    :param callback: Incoming Telegram callback query object.
    :param ai_service: Service instance for interacting with the GigaChat API.
    :param redis_client: Asynchronous Redis client used for caching the greeting.
    :param db_service: Database service for storing chat history.
    """
    
    ai_response = None
    cache_key = "start_greeting_text"
    try:
        cached_text = await redis_client.get(cache_key)
        if cached_text:
            ai_response = cached_text.decode("utf-8") if isinstance(cached_text, bytes) else cached_text
    except RedisError as e:
        print(f"Ошибка: {e}")   
    await callback.answer()
    if not ai_response:
        ai_response = await ai_service.get_response([{
            "role": "user", "content": "Поздоровайся c "
            " пользователем Telegram-бота"}])
        if ai_response:
            try:
                await redis_client.set(cache_key, ai_response, ex=3600)
            except RedisError as e: 
                print(f"Ошибка: {e}")
    assert callback.message is not None
    await callback.message.answer(text=ai_response)
    await db_service.save_message(user_id=callback.from_user.id, role="assistant", content=ai_response)
