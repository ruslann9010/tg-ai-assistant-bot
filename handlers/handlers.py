import io

from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton

from aiogram import Router, types, F
from aiogram.filters import CommandStart, Command
from aiogram.utils.chat_action import ChatActionSender
from aiogram.enums import ChatAction
from services.ai_service import AIService
from redis.asyncio import Redis, RedisError


router = Router()


@router.message(F.photo)
async def handle_upload_photo_message(message: types.Message, ai_service: AIService, redis_client: Redis, db_service):
    """Handle incoming Telegram messages containing photos.

    Applies Redis rate limiting, downloads the highest-resolution image into
    an in-memory buffer, uploads it to GigaChat storage, saves the conversation
    context to the database, and sends the AI-generated response back to the user.

    :param message: Incoming Telegram message object with a photo attachment.
    :param ai_service: Service instance for interacting with the GigaChat API.
    :param redis_client: Asynchronous Redis client used for rate limiting.
    :param db_service: Database service for storing and retrieving chat history.
    """
    
    user_id = message.from_user.id
    limit_key = f"rate_limit:{user_id}"
    is_allowed = await redis_client.set(limit_key, "1", ex=3, nx=True)
    if not is_allowed:
        ttl = await redis_client.ttl(limit_key)
        await message.answer(f"Подождите {ttl if ttl > 0 else 1} сек. перед следующим запросом.")
        return
    buffer = io.BytesIO()
    promt = message.caption or "Что изображено на картинке?"
    await message.bot.download(message.photo[-1], destination=buffer) # type: ignore
    image_bytes = buffer.getvalue()
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id): # type: ignore
        file_id_ = await ai_service.upload_image_photo(image_photo=image_bytes)
        await db_service.save_message(user_id, "user", f"[Изображение] {promt}")
        context = await db_service.get_context(user_id=user_id , limit=10)
        response =await ai_service.get_response(context, file_id_)
        await db_service.save_message(user_id, "assistant", response)
    await message.answer(response)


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
async def handle_user_message(message: types.Message, ai_service: AIService, redis_client: Redis, db_service):
    """Captures any text message from the user, saves it to DB, 
    
    and processes context via AIService.
    """

    if not message.text or not message.from_user: 
        return
    
    user_id = message.from_user.id
    limit_key = f"rate_limit:{user_id}"
    is_allowed = await redis_client.set(limit_key, "1", ex=3, nx=True)
    if not is_allowed:
        ttl = await redis_client.ttl(limit_key)
        await message.answer(f"Подождите {ttl if ttl > 0 else 1} сек. перед следующим запросом.")
        return
    await db_service.save_message(user_id=user_id, role="user", content=message.text)
    context = await db_service.get_context(user_id=user_id, limit=10)
    async with ChatActionSender(bot=message.bot, chat_id=message.chat.id, action=ChatAction.TYPING): # type: ignore
        ai_response = await ai_service.get_response(context)    
    await db_service.save_message(user_id=user_id, role="assistant", content=ai_response)  
    await message.answer(ai_response)


def get_ai_buttons():
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(text="Start", callback_data="press_start" )
    )
    return builder.as_markup()


@router.callback_query(lambda c: c.data == "press_start")
async def process_press_start(callback: types.CallbackQuery, ai_service: AIService, redis_client: Redis, db_service):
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
